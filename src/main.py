import json
import math
from pathlib import Path
import re
import sys
import tomllib
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from packages.python_kit.gdrive_helper import GDriveHelper
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Optional
from ollama import chat
from pydantic import BaseModel, create_model
from tqdm import tqdm
import openpyxl


class Main:

    GST_LOOKUP_URL = "https://hsncodefinder.app/api/search.php"

    def __init__(self):
        with open("config/kcd-inventory-config.toml", "rb") as f:
            self.config = tomllib.load(f)
        self.gdrive_helper = GDriveHelper()
        self.products: dict[str, dict[str, Any]] = {}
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
            options={"temperature": 0},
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
            field: (Optional[str], ...) for field in self.inventory_fields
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
        PriceSchema = create_model("GuessedSalePriceSchema", sale_price=(str, ...))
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
        result = self._call_model(prompt, PriceSchema, [front_path])
        value = result.get("sale_price")
        if not isinstance(value, str):
            raise ValueError(
                f"Ollama returned an invalid sale price for barcode {barcode}."
            )

        price_text = value.strip()
        if price_text.startswith("{") and price_text.endswith("}"):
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
        print(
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

    def _fetch_invoice_details(
        self, barcode: str, product: dict[str, Any]
    ) -> Optional[dict[str, Optional[str]]]:
        invoice_file = product["files"].get("invoice")
        if invoice_file is None:
            return None

        invoice_path = self._product_file_path(invoice_file)
        if not invoice_path.exists():
            raise FileNotFoundError(f"Invoice image not found: {invoice_path}")
        product_name = product.get("Item name*") or "unknown product"
        prompt = (
            "Read the attached invoice and identify the line for the product shown "
            f"in the other image (barcode {barcode}; product: {product_name}). "
            "Return its HSN code exactly as printed and the invoice line description. "
            "If the HSN cannot be read, use null. Do not infer an HSN."
        )
        InvoiceSchema = create_model(
            "InvoiceSchema",
            invoice_description=(Optional[str], ...),
            hsn=(Optional[str], ...),
        )
        return self._call_model(
            prompt,
            InvoiceSchema,
            [
                self._product_file_path(product["files"]["front"]),
                invoice_path,
            ],
        )

    def _normalize_hsn(self, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        digits = re.sub(r"\D", "", value)
        return digits if len(digits) in {2, 4, 6, 8} else None

    def _find_hsn_in_other_invoices(
        self,
        product: dict[str, Any],
        invoice_records: list[dict[str, str]],
    ) -> Optional[str]:
        if not invoice_records:
            return None

        TargetSchema = create_model("TargetHSNSchema", hsn=(Optional[str], ...))
        candidate_text = "\n".join(
            f"- Description: {record['description']}; HSN: {record['hsn']}"
            for record in invoice_records
        )
        target = {
            field: product.get(field)
            for field in ("Item name*", "Category")
            if product.get(field)
        }
        prompt = (
            "Find an invoice entry below for the same exact product as the target. "
            "Brand, variant, and size must match; do not match merely by category. "
            "Return the HSN from that entry only when the match is clear; otherwise "
            "return null.\n"
            f"Target product: {json.dumps(target, ensure_ascii=False)}\n"
            f"Invoice entries:\n{candidate_text}"
        )
        result = self._call_model(prompt, TargetSchema)
        hsn = self._normalize_hsn(result.get("hsn"))
        allowed_hsns = {record["hsn"] for record in invoice_records}
        return hsn if hsn in allowed_hsns else None

    def _guess_hsn_from_product(self, barcode: str, product: dict[str, Any]) -> str:
        GuessSchema = create_model("GuessedHSNSchema", hsn=(Optional[str], ...))
        facts = {
            field: product.get(field)
            for field in ("Item name*", "Category", "Brand", "Description")
            if product.get(field)
        }
        prompt = (
            "Using your product-classification knowledge, provide the most likely "
            "Indian HSN code for this product. Return only a 2, 4, 6, or 8 digit "
            "HSN code in the hsn field, or null if no useful classification is "
            f"possible. Product: {json.dumps(facts, ensure_ascii=False)}"
        )
        result = self._call_model(prompt, GuessSchema)
        hsn = self._normalize_hsn(result.get("hsn"))
        if hsn is None:
            raise ValueError(f"Ollama could not provide a valid HSN for {barcode}.")
        print(
            f"HSN guessed from LLM for barcode {barcode} "
            f"({facts.get('Item name*', 'unknown product')}): {hsn}"
        )
        return hsn

    def _fetch_gst_rate(self, hsn: str) -> str:
        query = urlencode({"type": "hsn", "q": hsn, "limit": 200})
        request = Request(
            f"{self.GST_LOOKUP_URL}?{query}",
            headers={"User-Agent": "kcd-inventory/1.0"},
        )
        with urlopen(request, timeout=15) as response:
            data = json.load(response)

        if not isinstance(data, dict):
            raise ValueError(f"GST lookup returned an invalid response for HSN {hsn}.")
        matches = data.get("matches")
        if not isinstance(matches, list):
            raise ValueError(f"GST lookup returned no HSN matches for {hsn}.")
        match = next(
            (
                item
                for item in matches
                if isinstance(item, dict) and str(item.get("c")) == hsn
            ),
            None,
        )
        if match is None:
            raise ValueError(f"GST lookup returned no exact HSN match for {hsn}.")

        rates = match.get("g")
        if not isinstance(rates, list) or not rates:
            raise ValueError(f"GST lookup returned no tax rates for HSN {hsn}.")
        rate_values: set[str] = set()
        for rate in rates:
            if not isinstance(rate, dict) or rate.get("rate") is None:
                continue
            try:
                numeric_rate = float(rate["rate"])
            except (TypeError, ValueError):
                continue
            rate_values.add(f"{numeric_rate:g}%")
        if not rate_values:
            raise ValueError(f"GST lookup returned no usable tax rates for HSN {hsn}.")
        return ", ".join(sorted(rate_values, key=lambda value: float(value[:-1])))

    def _guess_gst_rate(self, barcode: str, hsn: str, product: dict[str, Any]) -> str:
        TaxRateSchema = create_model("GuessedTaxRateSchema", tax_rate=(str, ...))
        facts = {
            field: product.get(field)
            for field in ("Item name*", "Category", "Brand", "Description")
            if product.get(field)
        }
        prompt = (
            "Estimate the most likely GST rate applicable in India for this product "
            "and HSN code using your knowledge of Indian GST classifications. Return "
            "one numeric percentage only (without the percent sign) in tax_rate; "
            "do not return a range or explanation. Product: "
            f"{json.dumps(facts, ensure_ascii=False)}; HSN: {hsn}"
        )
        result = self._call_model(prompt, TaxRateSchema)
        value = result.get("tax_rate")
        if not isinstance(value, str):
            raise ValueError(f"Ollama returned an invalid GST rate for HSN {hsn}.")
        rate_text = value.strip()
        if rate_text.startswith("{") and rate_text.endswith("}"):
            rate_text = rate_text[1:-1].strip()
        try:
            rate = float(rate_text.removesuffix("%").strip())
        except ValueError:
            raise ValueError(
                f"Ollama returned an invalid GST rate for HSN {hsn}: {value!r}."
            ) from None
        if not 0 <= rate <= 100:
            raise ValueError(f"Ollama returned an out-of-range GST rate: {value!r}.")

        guessed_rate = f"{rate:g}%"
        print(
            f"GST rate guessed from LLM for barcode {barcode} "
            f"(HSN {hsn}): {guessed_rate}"
        )
        return guessed_rate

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
            for drive_file in product["files"].values()
        ]
        incoming_ids = {drive_file["id"] for drive_file in incoming_files}
        files_to_move = [
            drive_file for drive_file in drive_files if drive_file["id"] in incoming_ids
        ]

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
            if (
                "Sale price" in self.inventory_fields
                and product["files"].get("mrp") is not None
                and not product.get("Sale price")
            ):
                product["Sale price"] = self._guess_sale_price(barcode, product)
            if "Opening stock quantity" in self.inventory_fields:
                product["Opening stock quantity"] = self._read_opening_stock(product)

        invoice_records: list[dict[str, str]] = []
        for barcode, product in tqdm(
            self.products.items(),
            total=len(self.products),
            desc="Reading invoice HSN",
            unit="prod",
        ):
            invoice_details = self._fetch_invoice_details(barcode, product)
            if invoice_details is None:
                continue
            hsn = self._normalize_hsn(invoice_details.get("hsn"))
            product["_invoice_hsn"] = hsn
            if hsn is not None:
                invoice_records.append(
                    {
                        "description": (
                            invoice_details.get("invoice_description")
                            or product.get("Item name*")
                            or "unknown product"
                        ),
                        "hsn": hsn,
                    }
                )

        for barcode, product in tqdm(
            self.products.items(),
            total=len(self.products),
            desc="Resolving HSN and GST",
            unit="prod",
        ):
            hsn = product.get("_invoice_hsn")
            if hsn is None:
                hsn = self._find_hsn_in_other_invoices(product, invoice_records)
            if hsn is None:
                hsn = self._guess_hsn_from_product(barcode, product)
            product["HSN"] = hsn

            if "Tax Rate" in self.inventory_fields:
                try:
                    product["Tax Rate"] = self._fetch_gst_rate(hsn)
                except (URLError, TimeoutError, OSError, ValueError) as error:
                    print(f"GST lookup failed for HSN {hsn} ({barcode}): {error}")
                    product["Tax Rate"] = self._guess_gst_rate(barcode, hsn, product)

        # store into an Excel file
        self._store_product_info_to_excel()


if __name__ == "__main__":
    main = Main()
    main.run()
