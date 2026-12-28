import os
from pathlib import Path
import sys
from packages.python_kit.gdrive_helper import GDriveHelper
from concurrent.futures import ThreadPoolExecutor, as_completed


class Main:

    def __init__(self):
        self.gdrive_helper = GDriveHelper()
        self.products = {}
        self.cnt_downloaded_images = 0

    def _download_product(self, product):
        download_dir = Path.home() / "Downloads" / "kcd-inventory" / "product-images"
        download_dir.mkdir(parents=True, exist_ok=True)
        dest_path = f"{download_dir}/{product['filename']}"
        self.gdrive_helper.download_file(product["image_gdrive_id"], dest_path)

    def run(self):
        # download the list of products
        images = self.gdrive_helper.get_folder_contents()
        for image in images:
            barcode, _ = os.path.splitext(image["name"])
            self.products[barcode] = {
                "filename": image["name"],
                "image_gdrive_id": image["id"],
            }

        # download all images
        with ThreadPoolExecutor(max_workers=16) as executor:
            futures = [
                executor.submit(self._download_product, product)
                for product in self.products.values()
            ]

            # Process results as soon as each finishes
            for future in as_completed(futures):
                try:
                    future.result()
                    self.cnt_downloaded_images += 1
                except Exception as e:
                    print(f"Download failed: {e}")
                    executor.shutdown(wait=False, cancel_futures=True)
                    sys.exit(1)
            print("All downloads are completed.")


if __name__ == "__main__":
    main = Main()
    main.run()
