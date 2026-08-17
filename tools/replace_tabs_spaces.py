# Open a list of files and check for tabs.
# Replace tabs with 2 spaces except when on end of line

import sys
from pathlib import Path


def process_file(file_path):
    path = Path(file_path)

    if not path.is_file():
        print(f"Skipping (not found): {file_path}")
        return

    try:
        with path.open("r", encoding="latin-1") as f:
            lines = f.readlines()

        modified_lines = []

        for line in lines:
            if line.endswith("\t\n"):
                # Remove tab before newline
                modified_lines.append(line[:-2] + "\n")
            elif line.endswith("\t"):
                # Remove tab at end of file (no newline)
                modified_lines.append(line[:-1])
            else:
                # Replace all other tabs with two spaces
                modified_lines.append(line.replace("\t", "  "))

        with path.open("w", encoding="latin-1") as f:
            f.writelines(modified_lines)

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
