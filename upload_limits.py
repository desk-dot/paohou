"""One definition for widget limits and byte-level validation. Units are MiB."""
MIB = 1024 * 1024
RECORD_MIB = 1
HISTORY_MIB = 5
CSV_MIB = 5
WORKSPACE_MIB = 30
IMAGE_MIB = 10
IMAGE_BATCH_MIB = 20
IMAGE_COUNT = 6


def check_size(data_or_size, limit_mib, label):
    size = data_or_size if isinstance(data_or_size, int) else len(data_or_size)
    if size > limit_mib * MIB:
        raise ValueError(f"{label}不能超过 {limit_mib} MiB")


def check_images(images):
    if not 1 <= len(images) <= IMAGE_COUNT:
        raise ValueError(f"每次请选择1–{IMAGE_COUNT}张截图")
    for data, _ in images:
        check_size(data, IMAGE_MIB, "单张截图")
    check_size(sum(len(data) for data, _ in images), IMAGE_BATCH_MIB, "截图总大小")
