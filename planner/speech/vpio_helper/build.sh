#!/bin/sh
# Builds vpio-helper next to this script (macOS, Xcode command line tools). Running it opens the microphone.
set -e
cd "$(dirname "$0")"
swiftc -O -o vpio-helper main.swift
echo "built $(pwd)/vpio-helper"
