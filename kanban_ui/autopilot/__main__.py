"""``python -m kanban_ui.autopilot <args>`` runs the slot CLI."""
import sys

from kanban_ui.autopilot import slots

if __name__ == "__main__":
    sys.exit(slots.main(["kanban", *sys.argv[1:]]))
