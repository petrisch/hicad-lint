# Open a list of files and check for the encoding.
# Save the file again in ANSI

import sys
from pathlib import Path


def validate_encoding(source_bytes: bytes) -> bool:
    """
    HiCAD files must be ANSI/Latin-1.

    Reject common Unicode BOMs before parsing.
    """

    if source_bytes.startswith(b"\xff\xfe"):
        return False

    if source_bytes.startswith(b"\xfe\xff"):
        return False

    if source_bytes.startswith(b"\xef\xbb\xbf"):
        return False

    return True


def fix_encoding(path) -> None:
    file = Path(path)

    raw = file.read_bytes()

    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        raise ValueError("File is not UTF-16 or UTF-8 with BOM.")

    file.write_bytes(text.encode("latin-1"))

    print(f"Converted {file} to Latin-1")


def process_file(file_path):
    path = Path(file_path)

    if not path.is_file():
        print(f"Skipping (not found): {file_path}")
        return

    try:
        with open(path, "rb") as f:
            source_bytes = f.read()

        if validate_encoding(source_bytes) is False:
            fix_encoding(path)

        print(f"Processed: {file_path}")

    except Exception as e:
        print(f"Error processing {file_path}: {e}")


def main():
    if len(sys.argv) != 2:
        print(f"Usage: {Path(sys.argv[0]).name} <filelist.txt>")
        sys.exit(1)

    filelist = Path(sys.argv[1])

    if not filelist.is_file():
        print(f"File list not found: {filelist}")
        sys.exit(1)

    with filelist.open("r", encoding="latin-1") as f:
        for line in f:
            file_path = line.strip()
            if file_path:
                process_file(file_path)


if __name__ == "__main__":
    main()
