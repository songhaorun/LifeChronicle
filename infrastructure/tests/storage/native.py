"""Run in one workload Pod. Fail closed on any unclassified exception."""
import sys


def execute(account, endpoint, op):
    if endpoint == "lc-objects":
        from botocore.exceptions import ClientError
        import objects
        try:
            version = objects.probe(account, op)
        except ClientError as error:
            if (error.response["Error"]["Code"] == "AccessDenied" and
                    error.response["ResponseMetadata"]["HTTPStatusCode"] == 403):
                return "deny:AccessDenied"
            raise
        return "allow" + (":" + version if version else "")
    if endpoint == "lc-clickhouse":
        import hot
        return hot.probe(account, op)
    import database
    return database.probe(account, endpoint, op)


if __name__ == "__main__":
    try:
        print(execute(*sys.argv[1:]))
    except Exception as exc:
        print("error:" + type(exc).__name__ + "Exception", file=sys.stderr, flush=True)
        sys.exit(1)
