import tomllib
from packages.python_kit.gdrive_helper import GDriveHelper


def main():
    gdrive_helper = GDriveHelper()
    var = gdrive_helper.get_folder_contents()
    print(var)


if __name__ == "__main__":
    main()
