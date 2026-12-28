import os
from pathlib import Path
import sys
import tomllib
from packages.python_kit.gdrive_helper import GDriveHelper
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Optional
from ollama import chat
from pydantic import create_model
from tqdm import tqdm


class Main:

    def __init__(self):
        with open("config/kcd-inventory-config.toml", "rb") as f:
            self.config = tomllib.load(f)
        self.gdrive_helper = GDriveHelper()
        self.products = {}

    def _download_product_images(self, product):
        dest_path = self._product_image_path(product)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        self.gdrive_helper.download_file(product["image_gdrive_id"], str(dest_path))

    def _product_image_path(self, product) -> Path:
        return (
            Path.home()
            / "Downloads"
            / "kcd-inventory"
            / "product-images"
            / product["filename"]
        )

    def _fetch_product_info(self, barcode: str, product) -> dict[str, Optional[str]]:
        image_path = self._product_image_path(product)
        if not image_path.exists():
            raise FileNotFoundError(f"Image not found: {image_path}")

        inventory_fields: list[str] = self.config["inventory_fields"]

        field_definitions: dict[str, Any] = {
            field: (Optional[str], None) for field in inventory_fields
        }
        ProductSchema = create_model("ProductSchema", **field_definitions)

        prompt = (
            "You are an Indian retail inventory assistant for KCD Mart. "
            "Extract product details from this package image and barcode.\n"
            f"Barcode: {barcode}\n\n"
            "Rules:\n"
            "- Use the exact barcode provided for the 'barcode' field.\n"
            "- If a field cannot be determined from the image, return null.\n"
            "- For 'item_name', combine Brand + Product Name + Variant/Size.\n"
            "- Leave business-only fields (opening_stock, purchase_price, sale_price, min_stock_level) as null \n"
            "- Return strictly as JSON."
        )

        response = chat(
            model="qwen3.5:9b",
            messages=[
                {
                    "role": "user",
                    "content": prompt,
                    "images": [str(image_path)],
                }
            ],
            format=ProductSchema.model_json_schema(),
            options={"temperature": 0},
            think=False,
        )

        if response.message.content is None:
            raise ValueError(
                f"Ollama returned an empty response for barcode {barcode}."
            )

        product_info = ProductSchema.model_validate_json(
            response.message.content
        ).model_dump()
        if "barcode" in inventory_fields:
            product_info["barcode"] = barcode
        return product_info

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
                executor.submit(self._download_product_images, product)
                for product in self.products.values()
            ]

            # Process results as soon as each finishes
            for future in tqdm(
                as_completed(futures),
                total=len(futures),
                desc="Downloading images",
                unit="img",
            ):
                try:
                    future.result()
                except Exception as e:
                    print(f"\nDownload failed: {e}")
                    executor.shutdown(wait=False, cancel_futures=True)
                    sys.exit(1)
            print("All downloads are completed.")

        # fetch all product info from LLM
        for barcode, product in tqdm(
            self.products.items(),
            total=len(self.products),
            desc="Extracting product info",
            unit="prod",
        ):
            info = self._fetch_product_info(barcode, product)
            product.update(info)


if __name__ == "__main__":
    main = Main()
    main.run()
