import os
import sys
from packages.python_kit.gdrive_helper import GDriveHelper
from concurrent.futures import ThreadPoolExecutor, as_completed

class Main:

    def __init__(self):
        self.products = {}
        self.cnt_downloaded_images = 0

    def _add_product_to_inventory(self, product):
        print(product)
    

    def run(self):
        # download the list of products
        gdrive_helper = GDriveHelper()
        images = gdrive_helper.get_folder_contents()
        for image in images:
            barcode, _ = os.path.splitext(image['name'])
            self.products[barcode] = { "image_gdrive_id" : image['id']}
        
        # download all images
        with ThreadPoolExecutor(max_workers=16) as executor:
          futures = [executor.submit(self._add_product_to_inventory, product) for product in self.products.items()]
          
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
