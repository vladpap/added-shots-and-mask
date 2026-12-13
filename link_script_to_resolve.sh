#!/bin/bash
# Create a symlink for a script in Resolve's Utility Scripts folder.
#
# Usage: ./link_script_to_resolve.sh <path-to-script>
#
# Checks that Resolve's Utility Scripts folder exists; when it does, the
# file passed as the argument gets a symlink in that folder under its own
# name, so Resolve lists it under Workspace > Scripts after a restart.
# The folder path is the macOS per-user location — the same one the
# Python scripts use for their settings. The script never overwrites a
# real file: an existing non-symlink at the link path is a hard error.

set -u

# The macOS per-user Resolve Scripts/Utility folder.
RESOLVE_UTILITY_DIR="$HOME/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility"

# Exactly one argument: the file to link.
if [ "$#" -ne 1 ]; then
    echo "Использование: $0 <путь-к-файлу-скрипта>"
    exit 1
fi

SOURCE_FILE="$1"

if [ ! -f "$SOURCE_FILE" ]; then
    echo "ОШИБКА: файл не найден: $SOURCE_FILE"
    exit 1
fi

if [ ! -d "$RESOLVE_UTILITY_DIR" ]; then
    echo "ОШИБКА: папка скриптов Resolve не найдена:"
    echo "  $RESOLVE_UTILITY_DIR"
    exit 1
fi

# Absolute source path, so the symlink does not depend on the folder it
# is created from.
SOURCE_ABS="$(cd "$(dirname "$SOURCE_FILE")" && pwd)/$(basename "$SOURCE_FILE")"
LINK_PATH="$RESOLVE_UTILITY_DIR/$(basename "$SOURCE_FILE")"

if [ "$SOURCE_ABS" = "$LINK_PATH" ]; then
    echo "Файл уже лежит в папке скриптов Resolve:"
    echo "  $LINK_PATH"
    exit 0
fi

# A real file or folder at the link path: never touch it.
if [ -e "$LINK_PATH" ] && [ ! -L "$LINK_PATH" ]; then
    echo "ОШИБКА: $LINK_PATH уже существует и не является симлинком;"
    echo "         скрипт ничего не перезаписывает."
    exit 1
fi

# Already linked to the same file: nothing to do.
if [ -L "$LINK_PATH" ] && [ "$(readlink "$LINK_PATH")" = "$SOURCE_ABS" ]; then
    echo "Симлинк уже существует и указывает туда же:"
    echo "  $LINK_PATH -> $SOURCE_ABS"
    exit 0
fi

ln -sfh "$SOURCE_ABS" "$LINK_PATH"
echo "Создан симлинк:"
echo "  $LINK_PATH -> $SOURCE_ABS"