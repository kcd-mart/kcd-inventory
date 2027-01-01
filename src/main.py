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
import openpyxl


class Main:

    def __init__(self):
        with open("config/kcd-inventory-config.toml", "rb") as f:
            self.config = tomllib.load(f)
        self.gdrive_helper = GDriveHelper()
        self.products = {}
        self.rootdir = Path(__file__).resolve().parent.parent
        self.product_info_prompt_template = (
            self.rootdir / "config" / "product_info_prompt.txt"
        ).read_text(encoding="utf-8")
        self.excel_template_path = self.rootdir / "config" / "excel_template.xlsx"
        self.inventory_fields = self._load_excel_fields()

    def _load_excel_fields(self) -> list[str]:
        if not self.excel_template_path.exists():
            raise FileNotFoundError(
                f"Excel template not found: {self.excel_template_path}"
            )
        wb = openpyxl.load_workbook(self.excel_template_path, read_only=True)
        try:
            ws = wb.active
            if ws is None:
                raise ValueError("Excel template has no active worksheet.")
            fields: list[str] = []
            for cell in ws[1]:
                if cell.value is None or not str(cell.value).strip():
                    break
                fields.append(str(cell.value).strip())
        finally:
            wb.close()
        if not fields:
            raise ValueError("Excel template header row (row 1) is empty.")
        if len(fields) != len(set(fields)):
            raise ValueError("Excel template contains duplicate column headers.")
        return fields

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

        inventory_fields = self.inventory_fields

        field_definitions: dict[str, Any] = {
            field: (Optional[str], ...) for field in inventory_fields
        }
        ProductSchema = create_model("ProductSchema", **field_definitions)

        prompt = self.product_info_prompt_template.format(barcode=barcode)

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
        for key, value in product_info.items():
            if isinstance(value, str) and value.strip().lower() == "null":
                product_info[key] = None
        if "Item code" in inventory_fields:
            product_info["Item code"] = barcode
        elif "barcode" in inventory_fields:
            product_info["barcode"] = barcode
        return product_info

    def _store_product_info_to_excel(self):
        build_dir = self.rootdir / "build"
        build_dir.mkdir(parents=True, exist_ok=True)
        output_path = build_dir / "kcd_inventory.xlsx"

        wb = openpyxl.load_workbook(self.excel_template_path)
        try:
            ws = wb.active
            if ws is None:
                raise ValueError("Excel template has no active worksheet.")

            for row_idx, product in enumerate(self.products.values(), start=2):
                for col_idx, field in enumerate(self.inventory_fields, start=1):
                    ws.cell(row=row_idx, column=col_idx, value=product.get(field))

            wb.save(output_path)
        finally:
            wb.close()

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

        # fetch all product info from LLM
        for barcode, product in tqdm(
            self.products.items(),
            total=len(self.products),
            desc="Extracting product info",
            unit="prod",
        ):
            info = self._fetch_product_info(barcode, product)
            product.update(info)

        # store into an Excel file
        self._store_product_info_to_excel()


if __name__ == "__main__":
    main = Main()
    main.run()
