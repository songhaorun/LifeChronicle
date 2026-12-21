import org.apache.flink.api.common.RuntimeExecutionMode;
import org.apache.flink.api.common.functions.OpenContext;
import org.apache.flink.api.common.functions.RichMapFunction;
import org.apache.flink.api.common.state.ValueState;
import org.apache.flink.api.common.state.ValueStateDescriptor;
import org.apache.flink.streaming.api.environment.StreamExecutionEnvironment;

/** A single keyed stream whose source offset and running sum must restore together. */
public final class Recovery {
    public static final class Sum extends RichMapFunction<Long, String> {
        private transient ValueState<Long> sum;
        private transient boolean first;

        @Override
        public void open(OpenContext context) {
            sum = getRuntimeContext().getState(new ValueStateDescriptor<>("sum-v1", Long.class));
            first = true;
        }

        @Override
        public String map(Long n) throws Exception {
            long prior = sum.value() == null ? 0 : sum.value();
            long next = prior + n;
            if (next != n * (n + 1) / 2) throw new IllegalStateException("offset/state mismatch");
            sum.update(next);
            String marker = first && prior > 0 ? "RESTORED" : "SUM";
            first = false;
            return marker + " " + n + " " + next;
        }
    }

    public static void main(String[] args) throws Exception {
        StreamExecutionEnvironment env = StreamExecutionEnvironment.getExecutionEnvironment();
        env.setRuntimeMode(RuntimeExecutionMode.STREAMING);
        env.setParallelism(1);
        env.setMaxParallelism(16);
        env.fromSequence(1, 1_000_000).uid("events-v1")
           // Pace before the shuffle so checkpoint barriers do not queue behind buffered events.
           .map(n -> { Thread.sleep(25); return n; }).returns(Long.class).uid("pace-v1")
           .keyBy(n -> 0).map(new Sum()).uid("sum-v1")
           .filter(line -> line.startsWith("RESTORED") || Long.parseLong(line.split(" ")[1]) % 100 == 0)
           .uid("sample-v1").print().uid("proof-v1");
        env.execute("state-proof");
    }
}
