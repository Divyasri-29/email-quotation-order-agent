import os
from typing import Any, Optional

import httpx


class SAPB1Error(RuntimeError):
    pass


class SAPB1Client:
    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self.base_url = os.getenv("SAP_B1_BASE_URL", "").rstrip("/")
        self.company_db = os.getenv("SAP_B1_COMPANY_DB", "")
        self.username = os.getenv("SAP_B1_USERNAME", "")
        self.password = os.getenv("SAP_B1_PASSWORD", "")
        verify_ssl = os.getenv("SAP_B1_VERIFY_SSL", "true").lower() == "true"
        timeout = float(os.getenv("SAP_B1_TIMEOUT_SECONDS", "30"))

        if not all((self.base_url, self.company_db, self.username, self.password)):
            raise SAPB1Error(
                "SAP B1 configuration is incomplete. Set SAP_B1_BASE_URL, "
                "SAP_B1_COMPANY_DB, SAP_B1_USERNAME, and SAP_B1_PASSWORD."
            )

        self.client = client or httpx.Client(verify=verify_ssl, timeout=timeout)
        self._logged_in = False

    def close(self) -> None:
        self.client.close()

    def login(self) -> None:
        response = self._send(
            "POST",
            f"{self.base_url}/Login",
            json={
                "CompanyDB": self.company_db,
                "UserName": self.username,
                "Password": self.password,
            },
        )
        self._raise_for_status(response, "SAP B1 login")
        self._logged_in = True

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if not self._logged_in:
            self.login()

        url = f"{self.base_url}/{path.lstrip('/')}"
        response = self._send(method, url, **kwargs)
        if response.status_code == 401:
            self._logged_in = False
            self.login()
            response = self._send(method, url, **kwargs)

        self._raise_for_status(response, f"SAP B1 {method} {path}")
        if not response.content:
            return {}

        try:
            result = response.json()
        except ValueError as exc:
            raise SAPB1Error(f"SAP B1 {method} {path} returned invalid JSON.") from exc

        if not isinstance(result, dict):
            raise SAPB1Error(f"SAP B1 {method} {path} returned an unexpected response.")
        return result

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self.client.request(method, url, **kwargs)
        except httpx.RequestError as exc:
            raise SAPB1Error(
                f"SAP B1 {method} request failed: {exc}"
            ) from exc

    def get_business_data(
        self, customer_name: str, items: list[dict[str, Any]]
    ) -> dict[str, Any]:
        customer_query = {
            "$filter": f"CardName eq '{self._odata_escape(customer_name)}'",
            "$select": "CardCode,CardName,CreditLimit,Frozen,Valid,PriceListNum",
            "$top": "10",
        }
        customers = self.request(
            "GET", "BusinessPartners", params=customer_query
        ).get("value", [])
        customer = self._unique_name_match(customers, "CardName", customer_name)

        if customer is None:
            return {"customers": [], "products": []}

        price_list = customer.get("PriceListNum")
        products = []
        for requested_item in items:
            description = requested_item.get("description", "").strip()
            if not description:
                continue
            item_query_value = self._odata_escape(description)
            item_query = {
                "$filter": (
                    f"contains(ItemName, '{item_query_value}') or "
                    f"contains('{item_query_value}', ItemName)"
                ),
                "$select": (
                    "ItemCode,ItemName,QuantityOnStock,InventoryItem,ItemPrices"
                ),
                "$top": "50",
            }
            matches = self.request("GET", "Items", params=item_query).get("value", [])
            item = self._best_item_match(matches, description)
            if item is None:
                continue

            price = self._item_price(item, price_list)
            inventory_item = self._sap_bool(item.get("InventoryItem", True))
            products.append(
                {
                    "material_id": item["ItemCode"],
                    "description": item["ItemName"],
                    "price": price,
                    "stock": (
                        float(item.get("QuantityOnStock", 0))
                        if inventory_item
                        else None
                    ),
                }
            )

        active = (
            self._sap_bool(customer.get("Valid", customer.get("ValidFor", True)))
            and not self._sap_bool(customer.get("Frozen", False))
        )
        return {
            "customers": [
                {
                    "customer_id": customer["CardCode"],
                    "name": customer["CardName"],
                    "credit_limit": float(customer.get("CreditLimit", 0)),
                    "status": "ACTIVE" if active else "INACTIVE",
                }
            ],
            "products": products,
        }

    def create_sales_quotation(self, quotation: dict[str, Any]) -> dict[str, Any]:
        existing = self._find_by_reference("Quotations", quotation["quotation_number"])
        if existing:
            return self._read_document("Quotations", existing["DocEntry"])

        lines = []
        for item in quotation["items"]:
            item_code = item.get("sap_item_code")
            if not item_code:
                raise SAPB1Error(
                    f"SAP item code is missing for '{item['description']}'."
                )
            lines.append(
                {
                    "ItemCode": item_code,
                    "Quantity": item["quantity"],
                    "UnitPrice": item["unit_price"],
                }
            )

        result = self.request(
            "POST",
            "Quotations",
            json={
                "CardCode": quotation["sap_customer_code"],
                "NumAtCard": quotation["quotation_number"],
                "DocCurrency": quotation["currency"],
                "DocumentLines": lines,
            },
        )
        if not result.get("DocEntry"):
            raise SAPB1Error("SAP B1 did not return a DocEntry for the Sales Quotation.")
        return self._read_document("Quotations", result["DocEntry"])

    def create_sales_order(self, quotation: dict[str, Any]) -> dict[str, Any]:
        quotation_docentry = quotation.get("sap_docentry")
        if quotation_docentry is None:
            raise SAPB1Error(
                "Cannot create an SAP Sales Order: the SAP Sales Quotation reference "
                "is missing."
            )

        existing = self._find_by_reference("Orders", quotation["quotation_number"])
        if existing:
            return self._read_document("Orders", existing["DocEntry"])

        document_lines = []
        for index, item in enumerate(quotation["items"]):
            document_lines.append(
                {
                    "ItemCode": item["sap_item_code"],
                    "Quantity": item["quantity"],
                    "BaseType": 23,
                    "BaseEntry": quotation_docentry,
                    "BaseLine": item.get("sap_line_number", index),
                }
            )

        result = self.request(
            "POST",
            "Orders",
            json={
                "CardCode": quotation["sap_customer_code"],
                "NumAtCard": quotation["quotation_number"],
                "DocumentLines": document_lines,
            },
        )
        if not result.get("DocEntry"):
            raise SAPB1Error("SAP B1 did not return a DocEntry for the Sales Order.")
        return self._read_document("Orders", result["DocEntry"])

    def _find_by_reference(
        self, entity: str, quotation_number: str
    ) -> Optional[dict[str, Any]]:
        query = {
            "$filter": f"NumAtCard eq '{self._odata_escape(quotation_number)}'",
            "$select": "DocEntry,DocNum,NumAtCard",
            "$top": "1",
        }
        documents = self.request("GET", entity, params=query).get("value", [])
        return documents[0] if documents else None

    def _read_document(self, entity: str, docentry: Any) -> dict[str, Any]:
        document = self.request("GET", f"{entity}({docentry})")
        if not document.get("DocNum"):
            raise SAPB1Error(f"SAP B1 returned an incomplete {entity} document.")
        return document

    @staticmethod
    def _unique_name_match(
        records: list[dict[str, Any]], field: str, requested_name: str
    ) -> Optional[dict[str, Any]]:
        matches = [
            record
            for record in records
            if str(record.get(field, "")).casefold() == requested_name.casefold()
        ]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _best_item_match(
        records: list[dict[str, Any]], requested_name: str
    ) -> Optional[dict[str, Any]]:
        requested = requested_name.casefold().strip()
        exact_matches = [
            record
            for record in records
            if str(record.get("ItemName", "")).casefold().strip() == requested
        ]
        if exact_matches:
            return exact_matches[0] if len(exact_matches) == 1 else None

        matches = [
            record
            for record in records
            if requested in str(record.get("ItemName", "")).casefold()
            or str(record.get("ItemName", "")).casefold() in requested
        ]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _item_price(item: dict[str, Any], price_list: Any) -> Optional[float]:
        if price_list is None:
            return None
        for item_price in item.get("ItemPrices", []):
            if str(item_price.get("PriceList")) == str(price_list):
                price = item_price.get("Price")
                return float(price) if price is not None else None
        return None

    @staticmethod
    def _odata_escape(value: str) -> str:
        return value.replace("'", "''")

    @staticmethod
    def _sap_bool(value: Any) -> bool:
        if isinstance(value, str):
            return value.casefold() in {"true", "yes", "tyes", "1", "y"}
        return bool(value)

    @staticmethod
    def _raise_for_status(response: httpx.Response, operation: str) -> None:
        if response.is_error:
            detail = response.text[:500]
            raise SAPB1Error(
                f"{operation} failed with HTTP {response.status_code}: {detail}"
            )
