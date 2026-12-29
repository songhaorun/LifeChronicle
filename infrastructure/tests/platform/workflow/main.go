// Synthetic durability probe. Run only against an isolated test namespace.
package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"os"
	"time"

	enum "go.temporal.io/api/enums/v1"
	historypb "go.temporal.io/api/history/v1"
	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/client"
	"go.temporal.io/sdk/temporal"
	"go.temporal.io/sdk/worker"
	"go.temporal.io/sdk/workflow"
)

const queue = "lc-recovery-v1"

func Probe(ctx workflow.Context) (string, error) {
	id := workflow.GetInfo(ctx).WorkflowExecution.ID
	var proceed bool
	selector := workflow.NewSelector(ctx)
	selector.AddReceive(workflow.GetSignalChannel(ctx, "resume"), func(c workflow.ReceiveChannel, _ bool) {
		c.Receive(ctx, &proceed)
	})
	selector.AddReceive(ctx.Done(), func(workflow.ReceiveChannel, bool) {})
	selector.Select(ctx)
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	if !proceed {
		return "", errors.New("resume rejected")
	}
	ctx = workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		StartToCloseTimeout: 3 * time.Second, ScheduleToCloseTimeout: time.Minute,
		RetryPolicy: &temporal.RetryPolicy{InitialInterval: time.Second, BackoffCoefficient: 2, MaximumAttempts: 4},
	})
	var result string
	err := workflow.ExecuteActivity(ctx, Exercise, id).Get(ctx, &result)
	return result, err
}

func Exercise(ctx context.Context, id string) (string, error) {
	switch activity.GetInfo(ctx).Attempt {
	case 1:
		return "", errors.New("synthetic transient failure")
	case 2:
		<-ctx.Done()
		return "", ctx.Err()
	}
	return id, nil
}

func run() error {
	if len(os.Args) != 3 || os.Args[2] == "" {
		return errors.New("expected command and synthetic key")
	}
	options := client.Options{HostPort: "127.0.0.1:7233", Namespace: "lc-recovery", Identity: "lc-probe-v1"}
	if os.Getenv("LC_KIND") == "yes" {
		const host = "workflows-temporal-frontend.lc-storage.svc"
		options.HostPort = host + ":7233"
		pair, err := tls.LoadX509KeyPair("/tls/tls.crt", "/tls/tls.key")
		if err != nil {
			return err
		}
		pem, err := os.ReadFile("/tls/ca.crt")
		roots := x509.NewCertPool()
		if err != nil || !roots.AppendCertsFromPEM(pem) {
			return errors.New("invalid workflow CA")
		}
		options.ConnectionOptions.TLS = &tls.Config{ServerName: host, RootCAs: roots, Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12}
	}
	c, err := client.Dial(options)
	if err != nil {
		return err
	}
	defer c.Close()
	id := "recovery/" + os.Args[2]
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	switch os.Args[1] {
	case "worker":
		w := worker.New(c, queue, worker.Options{MaxConcurrentActivityExecutionSize: 2})
		w.RegisterWorkflow(Probe)
		w.RegisterActivity(Exercise)
		return w.Run(worker.InterruptCh())
	case "start":
		_, err = c.ExecuteWorkflow(ctx, client.StartWorkflowOptions{ID: id, TaskQueue: queue, WorkflowIDReusePolicy: enum.WORKFLOW_ID_REUSE_POLICY_REJECT_DUPLICATE, WorkflowExecutionErrorWhenAlreadyStarted: true}, Probe)
		return err
	case "waiting":
		it := c.GetWorkflowHistory(ctx, id, "", false, enum.HISTORY_EVENT_FILTER_TYPE_ALL_EVENT)
		for it.HasNext() {
			event, err := it.Next()
			if err != nil {
				return err
			}
			if event.GetEventType() == enum.EVENT_TYPE_WORKFLOW_TASK_COMPLETED {
				return nil
			}
		}
		return errors.New("first task pending")
	case "offline":
		signaled := false
		it := c.GetWorkflowHistory(ctx, id, "", false, enum.HISTORY_EVENT_FILTER_TYPE_ALL_EVENT)
		for it.HasNext() {
			event, err := it.Next()
			if err != nil {
				return err
			}
			switch event.GetEventType() {
			case enum.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED:
				signaled = event.GetWorkflowExecutionSignaledEventAttributes().GetSignalName() == "resume"
			case enum.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED:
				return errors.New("worker continued during offline interval")
			}
		}
		if !signaled {
			return errors.New("offline signal not persisted")
		}
		return nil
	case "resume":
		return c.SignalWorkflow(ctx, id, "", "resume", true)
	case "cancel":
		if err := c.CancelWorkflow(ctx, id, ""); err != nil {
			return err
		}
		if err := c.GetWorkflow(ctx, id, "").Get(ctx, nil); !temporal.IsCanceledError(err) {
			return errors.New("cancellation not confirmed")
		}
		return nil
	case "verify":
		var result string
		if err = c.GetWorkflow(ctx, id, "").Get(ctx, &result); err != nil {
			return err
		}
		if result != id {
			return errors.New("unexpected activity result")
		}
		history := new(historypb.History)
		var attempts int32
		it := c.GetWorkflowHistory(ctx, id, "", false, enum.HISTORY_EVENT_FILTER_TYPE_ALL_EVENT)
		for it.HasNext() {
			event, err := it.Next()
			if err != nil {
				return err
			}
			if started := event.GetActivityTaskStartedEventAttributes(); started != nil {
				attempts = started.GetAttempt()
			}
			history.Events = append(history.Events, event)
		}
		if attempts < 3 {
			return errors.New("history missing Activity retries")
		}
		fmt.Println("History confirms successful Activity attempt", attempts)
		replay := worker.NewWorkflowReplayer()
		replay.RegisterWorkflow(Probe)
		if err := replay.ReplayWorkflowHistory(nil, history); err != nil {
			return err
		}
		incompatible := worker.NewWorkflowReplayer()
		incompatible.RegisterWorkflowWithOptions(func(ctx workflow.Context) (string, error) {
			return "", workflow.Sleep(ctx, time.Hour)
		}, workflow.RegisterOptions{Name: "Probe"})
		if incompatible.ReplayWorkflowHistory(nil, history) == nil {
			return errors.New("incompatible replay unexpectedly accepted")
		}
		return nil
	}
	return errors.New("unknown command")
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
