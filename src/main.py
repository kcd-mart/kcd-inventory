import os
import tomllib
from packages.python_kit.gdrive_helper import GDriveHelper


class Main:

    def __init__(self):
        self.products = []

    def run(self):
        gdrive_helper = GDriveHelper()
        images = gdrive_helper.get_folder_contents()
        for image in images:
            barcode, _ = os.path.splitext(image['name'])
            self.products.append({ "barcode" : barcode, "image_gdrive_id" : image['id']})
        print(self.products)
        # TODO: process each item in separate thread


if __name__ == "__main__":
    main = Main()
    main.run()
