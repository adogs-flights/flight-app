import io
import os
from functools import lru_cache

from minio import Minio

from runtime_secrets import secret_value

# 접속 정보는 비밀이 아니므로 환경변수로 받는다.
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "localhost:9000")
MINIO_SECURE = os.environ.get("MINIO_SECURE", "false").lower() == "true"
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "eticket-images")
# AWS S3는 서명에 리전이 필요하다. MinIO는 빈 값으로도 동작한다.
MINIO_REGION = os.environ.get("MINIO_REGION", "") or None

# 자격증명은 발행된 시크릿 세대에서 읽는다. 환경변수로 내려가지 않는다.
# 개발 환경에서는 secret_value가 os.environ으로 되돌아간다.
MINIO_ACCESS_KEY = secret_value("MINIO_ACCESS_KEY", "") or ""
MINIO_SECRET_KEY = secret_value("MINIO_SECRET_KEY", "") or ""

# 자격증명이 없으면 로컬 파일시스템에 저장한다.
# 개발 환경의 폴백이며, 운영에서 자격증명이 빠지면 이 경로를 타게 되므로
# 배포 후 실제로 오브젝트 스토리지에 쓰이는지 확인해야 한다
# (과거에 운영이 이 폴백으로 동작하고 있었다).
USE_LOCAL_STORAGE = not MINIO_ACCESS_KEY
LOCAL_STORAGE_DIR = os.environ.get(
    "LOCAL_STORAGE_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads"),
)


def _local_path(object_key: str) -> str:
    return os.path.join(LOCAL_STORAGE_DIR, object_key)


@lru_cache(maxsize=1)
def get_client() -> Minio:
    client = Minio(
        MINIO_ENDPOINT,
        access_key=MINIO_ACCESS_KEY,
        secret_key=MINIO_SECRET_KEY,
        secure=MINIO_SECURE,
        region=MINIO_REGION,
    )
    if not client.bucket_exists(MINIO_BUCKET):
        client.make_bucket(MINIO_BUCKET)
    return client


def upload_bytes(object_key: str, content: bytes, content_type: str) -> None:
    if USE_LOCAL_STORAGE:
        os.makedirs(LOCAL_STORAGE_DIR, exist_ok=True)
        path = _local_path(object_key)
        with open(path, "wb") as f:
            f.write(content)
        # content-type을 사이드카 파일에 함께 저장해 get_object가 복원한다.
        with open(path + ".ct", "w", encoding="utf-8") as f:
            f.write(content_type)
        return

    client = get_client()
    client.put_object(
        MINIO_BUCKET,
        object_key,
        io.BytesIO(content),
        length=len(content),
        content_type=content_type,
    )


def get_object(object_key: str) -> tuple[bytes, str]:
    """
    반환: (파일 바이트, content-type)
    """
    if USE_LOCAL_STORAGE:
        path = _local_path(object_key)
        with open(path, "rb") as f:
            content = f.read()
        content_type = "application/octet-stream"
        try:
            with open(path + ".ct", encoding="utf-8") as f:
                content_type = f.read().strip() or content_type
        except FileNotFoundError:
            pass
        return content, content_type

    client = get_client()
    response = client.get_object(MINIO_BUCKET, object_key)
    try:
        content = response.read()
        content_type = response.headers.get("content-type", "application/octet-stream")
    finally:
        response.close()
        response.release_conn()
    return content, content_type


def delete_object(object_key: str) -> None:
    """오브젝트를 영구 삭제한다. 없는 키는 조용히 무시한다."""
    if USE_LOCAL_STORAGE:
        path = _local_path(object_key)
        for p in (path, path + ".ct"):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
        return

    get_client().remove_object(MINIO_BUCKET, object_key)
