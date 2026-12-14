import argparse
import getpass
import sqlite3
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from account_store import AccountStore, MAX_PASSWORD, MIN_PASSWORD, USERNAME, clean_password, clean_username


def prompt_password():
    password = clean_password(getpass.getpass("New web password: "))
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Use {MIN_PASSWORD} to {MAX_PASSWORD} characters for the web password.")
    if password != clean_password(getpass.getpass("Repeat web password: ")):
        raise ValueError("The passwords did not match.")
    return password


def install_weather(name, filename):
    from core import Problem, atomic_bytes, safe_id
    from session import WEATHER_PROFILE, read_weather_profile

    safe_id(name)
    data = sys.stdin.buffer.read(128_001) if filename == "-" else Path(filename).read_bytes()
    if len(data) > 128_000:
        raise Problem("Weather preset is too large.")
    with NamedTemporaryFile(suffix=".ini") as preview:
        preview.write(data)
        preview.flush()
        read_weather_profile(Path(preview.name))
    atomic_bytes(WEATHER_PROFILE / f"{name}.ini", data)
    print(f"Installed weather profile {name}.")


def main():
    parser = argparse.ArgumentParser(description="Manage Paddock.zunayed7 web accounts.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list-users", help="List accounts and their current status.")
    add_user = commands.add_parser("add-user", help="Create an account.")
    add_user.add_argument("username")
    add_user.add_argument("--role", choices=["owner", "driver"], default="driver")
    for name in ("set-password", "disable-user", "enable-user"):
        commands.add_parser(name).add_argument("username")
    weather = commands.add_parser("import-weather", help="Import WeatherFX settings from a Content Manager server config.")
    weather.add_argument("name")
    weather.add_argument("file", help="Source ini file, or - to read standard input.")
    artwork = commands.add_parser("import-artwork", help="Add missing stock car and track artwork from an exported ZIP.")
    artwork.add_argument("file", help="Artwork ZIP, or - with file input redirection.")
    arguments = parser.parse_args()

    try:
        if arguments.command == "import-weather":
            install_weather(arguments.name, arguments.file)
            return
        if arguments.command == "import-artwork":
            from artwork import import_command

            import_command(arguments.file)
            return
        store = AccountStore()
        if arguments.command == "list-users":
            for user in store.list_users():
                account_status = "disabled" if user["disabled"] else "active"
                print(f'{user["username"]:<32} {user["role"]:<7} {account_status}')
            return

        username = clean_username(arguments.username)
        if not USERNAME.fullmatch(username):
            raise ValueError("Use 1 to 32 letters, digits, dots, underscores or hyphens. Begin with a letter or digit.")
        if arguments.command == "add-user":
            store.add_user(username, prompt_password(), arguments.role)
            print(f"Created {arguments.role} account {username}.")
        elif arguments.command == "set-password":
            store.set_password(username, prompt_password())
            print(f"Updated the password for {username} and signed out its sessions.")
        else:
            disabled = arguments.command == "disable-user"
            store.set_disabled(username, disabled)
            print(f'{"Disabled" if disabled else "Enabled"} {username}.')

    except sqlite3.IntegrityError:
        parser.exit(1, "An account with that username already exists.\n")
    except (EOFError, OSError, ValueError) as error:
        parser.exit(1, f"{error or 'No password was entered.'}\n")


if __name__ == "__main__":
    main()
