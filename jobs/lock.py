"""One lock for all jobs, kept in S3 (jobs/lock.json), so a refresh never rebuilds files while the nightly job does.

The lock used to be a file on the recorder machine's disk; the job machines share nothing but S3. It is taken with
S3's conditional write (create only if absent), and names its owner: the job, the machine and when it started, with
the job's time limit. A lock older than its own time limit belonged to a machine that died: the next job takes it
over (again with a conditional write, so two machines can't both take it).
"""
import json
import time

from botocore.exceptions import ClientError

KEY = "jobs/lock.json"
_TAKEN = ("PreconditionFailed", "ConditionalRequestConflict", "412")


def _code(e):
    return str(e.response.get("Error", {}).get("Code"))


def acquire(s3, bucket, owner, ttl_s, wait_s=0, poll_s=30, key=KEY, clock=time.time, sleep=time.sleep):
    """Take the lock for owner ({"job", "instance", "started", "ttl_s"}), waiting up to wait_s seconds for a live
    holder to release it. True if taken."""
    body = json.dumps(owner).encode()
    deadline = clock() + wait_s
    while True:
        try:
            s3.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*")
            return True
        except ClientError as e:
            if _code(e) not in _TAKEN:
                raise
        try:
            held = s3.get_object(Bucket=bucket, Key=key)
        except ClientError as e:
            if _code(e) in ("NoSuchKey", "404"):
                continue                                   # released in between: try again
            raise
        holder = json.loads(held["Body"].read())
        if clock() - holder.get("started", 0) > holder.get("ttl_s", ttl_s):
            try:                                           # abandoned: take it over, unless someone else just did
                s3.put_object(Bucket=bucket, Key=key, Body=body, IfMatch=held["ETag"])
                return True
            except ClientError as e:
                if _code(e) not in _TAKEN:
                    raise
        if clock() >= deadline:
            return False
        sleep(min(poll_s, max(deadline - clock(), 0)))


def release(s3, bucket, owner, key=KEY):
    """Release the lock if owner still holds it. True if released."""
    try:
        holder = json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
    except ClientError as e:
        if _code(e) in ("NoSuchKey", "404"):
            return False
        raise
    if (holder.get("instance"), holder.get("started")) != (owner.get("instance"), owner.get("started")):
        return False
    s3.delete_object(Bucket=bucket, Key=key)
    return True
