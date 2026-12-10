import os
import unittest
from unittest.mock import patch

import httpx

from sap_b1_client import SAPB1Client


class SAPB1ClientTests(unittest.TestCase):
    def test_reads_sap_customer_price_and_stock_for_validation(self):
        def handle_request(request):
            if request.url.path.endswith("/Login"):
                return httpx.Response(200, json={})
            if request.url.path.endswith("/BusinessPartners"):
                return httpx.Response(
                    200,
                    json={
                        "value": [
                            {
                                "CardCode": "C1001",
                                "CardName": "Acme Ltd",
                                "CreditLimit": 1000,
                                "Frozen": "tNO",
                                "Valid": "tYES",
                                "PriceListNum": 2,
                            }
                        ]
                    },
                )
            if request.url.path.endswith("/Items"):
                return httpx.Response(
                    200,
                    json={
                        "value": [
                            {
                                "ItemCode": "ITEM-1",
                                "ItemName": "Widget",
                                "QuantityOnStock": 10,
                                "InventoryItem": "tYES",
                                "ItemPrices": [
                                    {"PriceList": 1, "Price": 25},
                                    {"PriceList": 2, "Price": 17.5},
                                ],
                            }
                        ]
                    },
                )
            return httpx.Response(404, json={"error": "Unexpected request"})

        with patch.dict(
            os.environ,
            {
                "SAP_B1_BASE_URL": "https://sap.example.test/b1s/v1",
                "SAP_B1_COMPANY_DB": "COMPANY",
                "SAP_B1_USERNAME": "user",
                "SAP_B1_PASSWORD": "password",
            },
        ):
            sap = SAPB1Client(
                client=httpx.Client(transport=httpx.MockTransport(handle_request))
            )
            try:
                data = sap.get_business_data(
                    "Acme Ltd",
                    [{"description": "Widget", "quantity": "2"}],
                )
            finally:
                sap.close()

        self.assertEqual(data["customers"][0]["customer_id"], "C1001")
        self.assertEqual(data["customers"][0]["status"], "ACTIVE")
        self.assertEqual(data["products"][0]["material_id"], "ITEM-1")
        self.assertEqual(data["products"][0]["price"], 17.5)
        self.assertEqual(data["products"][0]["stock"], 10)

    def test_creates_quote_and_converts_it_to_a_based_sales_order(self):
        requests = []

        def handle_request(request):
            requests.append(request)
            path = request.url.path
            method = request.method

            if path.endswith("/Login"):
                return httpx.Response(
                    200,
                    json={},
                    headers={"Set-Cookie": "B1SESSION=test-session; Path=/"},
                )
            if path.endswith("/Quotations") and method == "GET":
                return httpx.Response(200, json={"value": []})
            if path.endswith("/Quotations") and method == "POST":
                return httpx.Response(201, json={"DocEntry": 41})
            if path.endswith("/Quotations(41)"):
                return httpx.Response(
                    200,
                    json={
                        "DocEntry": 41,
                        "DocNum": 24001,
                        "DocTotal": 118,
                        "VatSum": 18,
                        "DocCurrency": "USD",
                        "DocumentLines": [
                            {
                                "LineNum": 0,
                                "ItemCode": "ITEM-1",
                                "Quantity": 2,
                                "UnitPrice": 50,
                                "LineTotal": 100,
                            }
                        ],
                    },
                )
            if path.endswith("/Orders") and method == "GET":
                return httpx.Response(200, json={"value": []})
            if path.endswith("/Orders") and method == "POST":
                return httpx.Response(201, json={"DocEntry": 52})
            if path.endswith("/Orders(52)"):
                return httpx.Response(
                    200,
                    json={
                        "DocEntry": 52,
                        "DocNum": 33001,
                        "DocTotal": 118,
                        "VatSum": 18,
                        "DocCurrency": "USD",
                    },
                )
            return httpx.Response(404, json={"error": "Unexpected request"})

        with patch.dict(
            os.environ,
            {
                "SAP_B1_BASE_URL": "https://sap.example.test/b1s/v1",
                "SAP_B1_COMPANY_DB": "COMPANY",
                "SAP_B1_USERNAME": "user",
                "SAP_B1_PASSWORD": "password",
            },
        ):
            http_client = httpx.Client(transport=httpx.MockTransport(handle_request))
            sap = SAPB1Client(client=http_client)
            try:
                quote = sap.create_sales_quotation(
                    {
                        "quotation_number": "QT1234ABCD",
                        "sap_customer_code": "C1001",
                        "currency": "USD",
                        "items": [
                            {
                                "description": "Widget",
                                "sap_item_code": "ITEM-1",
                                "quantity": 2,
                                "unit_price": 50,
                            }
                        ],
                    }
                )
                order = sap.create_sales_order(
                    {
                        "quotation_number": "QT1234ABCD",
                        "sap_customer_code": "C1001",
                        "sap_docentry": quote["DocEntry"],
                        "items": [
                            {
                                "sap_item_code": "ITEM-1",
                                "quantity": 2,
                                "sap_line_number": 0,
                            }
                        ],
                    }
                )
            finally:
                sap.close()

        self.assertEqual(quote["DocNum"], 24001)
        self.assertEqual(order["DocNum"], 33001)
        order_request = next(
            request
            for request in requests
            if request.method == "POST" and request.url.path.endswith("/Orders")
        )
        order_line = order_request.read()
        self.assertIn(b'"BaseType":23', order_line)
        self.assertIn(b'"BaseEntry":41', order_line)
        self.assertIn(b'"BaseLine":0', order_line)


if __name__ == "__main__":
    unittest.main()
