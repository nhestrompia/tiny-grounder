"""The sidecar's entry point: ``grounder-engine serve ...`` (any grounder-voice subcommand works the same way)."""
import sys

from grounder_planner.assistant.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
