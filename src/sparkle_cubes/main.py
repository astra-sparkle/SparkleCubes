"""Entry point that starts the user-session D-Bus service."""

from sparkle_cubes.ipc.dbus_service import main


if __name__ == "__main__":
    raise SystemExit(main())
