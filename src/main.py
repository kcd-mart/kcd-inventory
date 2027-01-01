import json
import math
import os
from pathlib import Path
import re
import sys
import tomllib
from packages.python_kit.gdrive_helper import GDriveHelper
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Optional
from ollama import chat
from pydantic import BaseModel, create_model
from tqdm import tqdm
import openpyxl


class SalePriceValueSchema(BaseModel):
    value: str | float


class GuessedSalePriceSchema(BaseModel):
    sale_price: str | float | SalePriceValueSchema


class Main:

    def __init__(self):
        with open("config/kcd-inventory-config.toml", "rb") as f:
            self.config = tomllib.load(f)
        self.gdrive_helper = GDriveHelper()
        self.products: dict[str, dict[str, Any]] = {}
        self._guesswork_log_entries: list[str] = []
        self.rootdir = Path(__file__).resolve().parent.parent
        self.product_info_prompt_template = (
            self.rootdir / "config" / "product_info_prompt.txt"
        ).read_text(encoding="utf-8")
        self.excel_template_path = self.rootdir / "config" / "excel_template.xlsx"
        self.inventory_fields = self._load_excel_fields()

    def _index_drive_files(self, drive_files: list[dict[str, str]]) -> None:
        suffixes = (
            ("_mrp.jpg", "mrp"),
            ("_details.txt", "details"),
            ("_invoice.jpg", "invoice"),
            (".jpg", "front"),
        )
        self.products = {}

        for drive_file in drive_files:
            name = Path(drive_file["name"]).name
            lower_name = name.lower()
            for suffix, file_type in suffixes:
                if lower_name.endswith(suffix):
                    barcode = name[: -len(suffix)]
                    if not barcode:
                        break
                    product = self.products.setdefault(barcode, {"files": {}})
                    files = product["files"]
                    if file_type in files:
                        raise ValueError(
                            f"Multiple {file_type} files found for barcode {barcode}."
                        )
                    files[file_type] = drive_file
                    break

        for barcode, product in self.products.items():
            missing = {"front", "details"} - product["files"].keys()
            if missing:
                missing_names = ", ".join(sorted(missing))
                raise ValueError(
                    f"Barcode {barcode} is missing required file(s): {missing_names}."
                )

    def _product_file_path(self, drive_file: dict[str, str]) -> Path:
        return (
            Path.home()
            / "Downloads"
            / "kcd-inventory"
            / "product-images"
            / Path(drive_file["name"]).name
        )

    def _download_product_file(self, drive_file: dict[str, str]) -> None:
        dest_path = self._product_file_path(drive_file)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        self.gdrive_helper.download_file(drive_file["id"], str(dest_path))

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

    def _record_guesswork(self, entry: str) -> None:
        self._guesswork_log_entries.append(entry)

    def _write_guesswork_log(self) -> None:
        log_path = self.rootdir / "build" / "guesswork.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "\n".join(self._guesswork_log_entries)
            + ("\n" if self._guesswork_log_entries else ""),
            encoding="utf-8",
        )
        if self._guesswork_log_entries:
            print(f"Guesswork details written to {log_path}")

    def _call_model(
        self,
        prompt: str,
        response_schema: type[BaseModel],
        images: Optional[list[Path]] = None,
    ) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "user", "content": prompt}
        if images:
            message["images"] = [str(image) for image in images]
        response = chat(
            model="qwen3.5:9b",
            messages=[message],
            format=response_schema.model_json_schema(),
            options={
                "temperature": 0,
                "num_ctx": int(os.environ.get("KCD_INVENTORY_OLLAMA_NUM_CTX", "16384")),
                "repeat_penalty": 1.1,
                "repeat_last_n": 64,
            },
            think=False,
        )
        if response.message.content is None:
            raise ValueError("Ollama returned an empty response.")

        result = response_schema.model_validate_json(
            response.message.content
        ).model_dump()
        for key, value in result.items():
            if isinstance(value, str) and value.strip().lower() == "null":
                result[key] = None
        return result

    def _fetch_product_info(
        self, barcode: str, product: dict[str, Any]
    ) -> dict[str, Optional[str]]:
        front_path = self._product_file_path(product["files"]["front"])
        if not front_path.exists():
            raise FileNotFoundError(f"Product image not found: {front_path}")

        images = [front_path]
        mrp_file = product["files"].get("mrp")
        if mrp_file is not None:
            mrp_path = self._product_file_path(mrp_file)
            if not mrp_path.exists():
                raise FileNotFoundError(f"MRP image not found: {mrp_path}")
            images.append(mrp_path)

        field_definitions: dict[str, Any] = {
            field: (Optional[str], ...)
            for field in self.inventory_fields
            if field not in {"HSN", "Tax Rate"}
        }
        ProductSchema = create_model("ProductSchema", **field_definitions)
        prompt = self.product_info_prompt_template.format(barcode=barcode)
        prompt = re.sub(r"'Sale price',\s*", "", prompt, count=1)
        if mrp_file is not None:
            prompt += (
                "\nThe first image is the product front. The second image is the "
                "MRP label; extract its MRP value into 'Sale price'."
            )
        else:
            prompt += "\nNo MRP label is provided; leave 'Sale price' null."
        product_info = self._call_model(prompt, ProductSchema, images)
        if "Item code" in self.inventory_fields:
            product_info["Item code"] = barcode
        elif "barcode" in self.inventory_fields:
            product_info["barcode"] = barcode
        return product_info

    def _guess_sale_price(self, barcode: str, product: dict[str, Any]) -> str:
        facts = {
            field: product.get(field)
            for field in ("Item name*", "Category", "Brand", "Description")
            if product.get(field)
        }
        prompt = (
            "Estimate the current Indian retail MRP in INR for this exact product "
            "and package using your product knowledge. Return one numeric amount "
            "only, without a currency symbol or explanation, in sale_price. "
            f"Product details: {json.dumps(facts, ensure_ascii=False)}; "
            f"barcode: {barcode}"
        )
        front_path = self._product_file_path(product["files"]["front"])
        result = self._call_model(prompt, GuessedSalePriceSchema, [front_path])
        value = result.get("sale_price")
        if isinstance(value, dict):
            value = value.get("value")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(
                f"Ollama returned an invalid sale price for barcode {barcode}."
            )

        price_text = str(value).strip()
        if price_text.startswith("{") and price_text.endswith("}"):
            try:
                wrapped_price = json.loads(price_text)
            except json.JSONDecodeError:
                wrapped_price = None
            if isinstance(wrapped_price, dict) and "value" in wrapped_price:
                wrapped_price = wrapped_price["value"]
                if isinstance(wrapped_price, (str, int, float)) and not isinstance(
                    wrapped_price, bool
                ):
                    price_text = str(wrapped_price).strip()
            else:
                price_text = price_text[1:-1].strip()
        price_text = re.sub(
            r"^(?:\u20b9|INR|Rs\.?)\s*", "", price_text, flags=re.IGNORECASE
        ).replace(",", "")
        try:
            price = float(price_text)
        except ValueError:
            raise ValueError(
                f"Ollama returned an invalid sale price for barcode {barcode}: "
                f"{value!r}."
            ) from None
        if not math.isfinite(price) or price <= 0:
            raise ValueError(
                f"Ollama returned a non-positive sale price for barcode {barcode}: "
                f"{value!r}."
            )

        guessed_price = f"{price:g}"
        self._record_guesswork(
            f"MRP guessed from LLM for barcode {barcode} "
            f"({facts.get('Item name*', 'unknown product')}): {guessed_price}"
        )
        return guessed_price

    def _read_opening_stock(self, product: dict[str, Any]) -> str:
        details_path = self._product_file_path(product["files"]["details"])
        if not details_path.exists():
            raise FileNotFoundError(f"Product details not found: {details_path}")
        count_values = []
        for line in details_path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition(":")
            if separator and key.strip().casefold() == "count":
                count_values.append(value.strip())
        if len(count_values) != 1 or not count_values[0]:
            raise ValueError(
                f"Expected exactly one non-empty count field in {details_path}."
            )
        return count_values[0]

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
        self._guesswork_log_entries.clear()
        downloaded_folder_id = self.gdrive_helper.get_or_create_subfolder("downloaded")
        incoming_files = [
            drive_file
            for drive_file in self.gdrive_helper.get_folder_contents()
            if drive_file.get("mimeType") != "application/vnd.google-apps.folder"
        ]
        archived_files = [
            drive_file
            for drive_file in self.gdrive_helper.get_folder_contents(
                downloaded_folder_id
            )
            if drive_file.get("mimeType") != "application/vnd.google-apps.folder"
        ]

        files_by_name: dict[str, dict[str, str]] = {}
        for drive_file in archived_files:
            if drive_file["name"] in files_by_name:
                raise ValueError(
                    f"Duplicate file name in Google Drive/downloaded: "
                    f"{drive_file['name']}"
                )
            files_by_name[drive_file["name"]] = drive_file
        incoming_by_name: dict[str, dict[str, str]] = {}
        for drive_file in incoming_files:
            if drive_file["name"] in incoming_by_name:
                raise ValueError(
                    f"Duplicate file name in Google Drive: {drive_file['name']}"
                )
            incoming_by_name[drive_file["name"]] = drive_file
        files_by_name.update(incoming_by_name)

        self._index_drive_files(list(files_by_name.values()))
        drive_files = [
            drive_file
            for product in self.products.values()
            for file_type, drive_file in product["files"].items()
            if file_type != "invoice"
        ]
        files_to_move = incoming_files

        with ThreadPoolExecutor(max_workers=16) as executor:
            futures = [
                executor.submit(self._download_product_file, drive_file)
                for drive_file in drive_files
            ]

            for future in tqdm(
                as_completed(futures),
                total=len(futures),
                desc="Downloading product files",
                unit="file",
            ):
                try:
                    future.result()
                except Exception as e:
                    print(f"\nDownload failed: {e}")
                    executor.shutdown(wait=False, cancel_futures=True)
                    sys.exit(1)

        with ThreadPoolExecutor(max_workers=16) as executor:
            futures = [
                executor.submit(
                    self.gdrive_helper.move_file,
                    drive_file["id"],
                    downloaded_folder_id,
                )
                for drive_file in files_to_move
            ]

            for future in tqdm(
                as_completed(futures),
                total=len(futures),
                desc="Moving files to Drive/downloaded",
                unit="file",
            ):
                try:
                    future.result()
                except Exception as e:
                    print(f"\nDrive move failed: {e}")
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
            for field in ("HSN", "Tax Rate"):
                if field in self.inventory_fields:
                    product[field] = None
            if (
                "Sale price" in self.inventory_fields
                and product["files"].get("mrp") is not None
                and not product.get("Sale price")
            ):
                product["Sale price"] = self._guess_sale_price(barcode, product)
            if "Opening stock quantity" in self.inventory_fields:
                product["Opening stock quantity"] = self._read_opening_stock(product)

        # store into an Excel file
        self._store_product_info_to_excel()
        self._write_guesswork_log()


if __name__ == "__main__":
    main = Main()
    main.run()
