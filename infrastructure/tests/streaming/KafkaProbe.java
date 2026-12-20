import java.nio.file.*;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.ExecutionException;
import org.apache.kafka.clients.admin.*;
import org.apache.kafka.clients.consumer.*;
import org.apache.kafka.clients.producer.*;
import org.apache.kafka.common.*;
import org.apache.kafka.common.errors.*;
import org.apache.kafka.common.acl.AclOperation;
import org.apache.kafka.common.serialization.*;

/** Ephemeral mTLS test client. Never emit configuration, exceptions or payloads. */
public final class KafkaProbe {
    static final String RAW = "lc.raw.events.v1";
    static final Properties config = new Properties();

    static String read(String file) throws Exception {
        return Files.readString(Path.of("/auth", file));
    }

    static Properties settings() throws Exception {
        Properties p = new Properties();
        p.put("bootstrap.servers", "events-kafka-bootstrap.lc-streaming.svc:9093");
        p.put("security.protocol", "SSL");
        p.put("ssl.endpoint.identification.algorithm", "https");
        p.put("ssl.truststore.type", "PEM");
        p.put("ssl.truststore.certificates", read("ca.crt"));
        p.put("ssl.keystore.type", "PEM");
        p.put("ssl.keystore.key", read("user.key"));
        p.put("ssl.keystore.certificate.chain", read("user.crt"));
        p.put("request.timeout.ms", "5000");
        p.put("default.api.timeout.ms", "15000");
        return p;
    }

    static String write(String topic, boolean readerProbe) throws Exception {
        config.put("acks", "all");
        // A read-only principal may be rejected by InitProducerId before the
        // broker checks Produce. Only the forbidden reader probe skips that RPC.
        config.put("enable.idempotence", Boolean.toString(!readerProbe));
        // Preserve broker errors when retries run out before the delivery deadline.
        config.put("retries", "2");
        config.put("max.block.ms", "15000");
        config.put("delivery.timeout.ms", "12000");
        try (var p = new KafkaProducer<>(config, new ByteArraySerializer(), new ByteArraySerializer())) {
            byte[] key = Files.readAllBytes(Path.of("/probe", topic.equals(RAW) ? "key" : "error-key"));
            byte[] value = topic.equals(RAW) ? Base64.getDecoder().decode(System.in.readAllBytes())
                                             : Files.readAllBytes(Path.of("/probe/fixture"));
            try {
                RecordMetadata ack = p.send(new ProducerRecord<>(topic, 0, key, value)).get();
                if (!ack.hasOffset()) throw new IllegalStateException();
                return "ack:" + ack.offset();
            } catch (ExecutionException ex) {
                if (ex.getCause() instanceof NotEnoughReplicasException ||
                        ex.getCause() instanceof NotEnoughReplicasAfterAppendException ||
                        ex.getCause() instanceof org.apache.kafka.common.errors.TimeoutException) {
                    return "NO_ACK:" + ex.getCause().getClass().getSimpleName();
                }
                throw ex;
            }
        }
    }

    static String consume(String topic, String group, long offset) throws Exception {
        boolean verify = offset >= 0;
        byte[] expected = verify ? Base64.getDecoder().decode(System.in.readAllBytes()) : null;
        config.put("auto.offset.reset", "earliest");
        config.put("enable.auto.commit", "false");
        config.put("allow.auto.create.topics", "false");
        if (!group.equals("-")) config.put("group.id", group);
        try (var c = new KafkaConsumer<>(config, new ByteArrayDeserializer(), new ByteArrayDeserializer())) {
            TopicPartition partition = new TopicPartition(topic, 0);
            if (group.equals("-") || verify) {
                c.assign(List.of(partition));
                c.seek(partition, Math.max(0, offset));
            } else {
                c.subscribe(List.of(topic));
            }
            long end = System.nanoTime() + Duration.ofSeconds(20).toNanos();
            while (System.nanoTime() < end) {
                var records = c.poll(Duration.ofSeconds(1));
                for (var record : records) {
                    if (verify && record.offset() == offset && Arrays.equals(record.key(), Files.readAllBytes(Path.of("/probe/key")))
                            && Arrays.equals(record.value(), expected))
                        return "allow";
                }
                if (!verify && !c.assignment().isEmpty()) {
                    c.endOffsets(c.assignment());
                    if (!group.equals("-")) c.commitSync();
                    return "allow";
                }
            }
            throw new IllegalStateException("no assignment or matching record");
        }
    }

    static String probe(String[] a) throws Exception {
        String op = a[0], topic = a[1], group = a[2];
        switch (op) {
            case "produce-registered": case "produce-derived": case "produce": case "write-raw":
                return write(topic, op.equals("produce"));
            case "consume": case "consume-hot": case "consume-lake": case "consume-registered":
            case "read-hot": case "read-lake": case "verify":
                return consume(topic, group, Long.parseLong(a[3]));
            default:
                try (var admin = Admin.create(config)) {
                    switch (op) {
                        case "inspect":
                            List<String> topics = List.of(topic.split(","));
                            var descriptions = admin.describeTopics(topics,
                                new DescribeTopicsOptions().includeAuthorizedOperations(true))
                                .allTopicNames().get();
                            Set<AclOperation> expected = Set.of(AclOperation.DESCRIBE,
                                group.equals("-") ? AclOperation.WRITE : AclOperation.READ);
                            for (var name : topics) {
                                var description = descriptions.get(name);
                                if (description.partitions().size() != 3 ||
                                        !expected.equals(description.authorizedOperations()))
                                    throw new IllegalStateException("unexpected permissions or partition count");
                                for (var partition : description.partitions()) {
                                    if (partition.replicas().size() != 3 || partition.isr().size() != 3)
                                        throw new IllegalStateException("replication not converged");
                                }
                            }
                            break;
                        case "unregistered-topic":
                            admin.describeTopics(List.of("lc.unregistered.v1")).allTopicNames().get();
                            break;
                        case "other-consumer-group":
                            admin.listConsumerGroupOffsets("lc-foreign-v1").partitionsToOffsetAndMetadata().get();
                            break;
                        case "create-topic":
                            admin.createTopics(List.of(new NewTopic("lc.forbidden.v1", 3, (short) 3))).all().get();
                            break;
                        case "isr":
                            var part = admin.describeTopics(List.of(RAW)).allTopicNames().get().get(RAW).partitions().get(0);
                            return part.leader().id() + ":" + part.isr().size();
                        default: throw new IllegalArgumentException();
                    }
                    return "allow";
                }
        }
    }

    public static void main(String[] args) {
        try {
            config.putAll(settings());
            System.out.println(probe(args));
        } catch (Throwable ex) {
            Throwable error = ex instanceof ExecutionException ? ex.getCause() : ex;
            boolean group = args[0].equals("other-consumer-group");
            if (group ? error instanceof GroupAuthorizationException : error instanceof TopicAuthorizationException)
                System.out.println("deny:" + error.getClass().getSimpleName());
            else {
                System.out.println("error:" + error.getClass().getSimpleName());
                return;
            }
        }
    }
}
