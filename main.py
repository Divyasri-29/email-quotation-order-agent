from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import JSONResponse

import os
import io
import uuid
import json
import base64
import shutil
import sqlite3
import random
from pathlib import Path
import threading
import time
import fitz
import PyPDF2

from PIL import Image
import requests
import re
from msal import ConfidentialClientApplication
from datetime import datetime
from docx import Document

from email import policy
from email.parser import BytesParser

from dotenv import load_dotenv

from openai import OpenAI
from sap_b1_client import SAPB1Client, SAPB1Error
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
# ==========================================================
# Load Environment Variables
# ==========================================================

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")

if not OPENAI_API_KEY:
    raise Exception("OPENAI_API_KEY not found inside .env")

client = OpenAI(
    api_key=OPENAI_API_KEY
)

TENANT_ID = os.getenv("TENANT_ID")
CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
EMAIL_USER = os.getenv("EMAIL_USER")
SAP_B1_MODE = os.getenv("SAP_B1_MODE", "mock").strip().lower()
if SAP_B1_MODE not in {"mock", "service_layer"}:
    raise ValueError("SAP_B1_MODE must be 'mock' or 'service_layer'.")

_sap_b1_client = None
_sap_b1_client_lock = threading.Lock()


def get_sap_b1_client():
    global _sap_b1_client
    with _sap_b1_client_lock:
        if _sap_b1_client is None:
            _sap_b1_client = SAPB1Client()
        return _sap_b1_client


# ==========================================================
# FastAPI
# ==========================================================

app = FastAPI(

    title="Email → Quotation → Order AI Agent",

    description="AI Agent for SAP Sales Automation",

    version="1.0"

)


@app.exception_handler(SAPB1Error)
async def sap_b1_error_handler(request, exc):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


# ==========================================================
# Constants
# ==========================================================

UPLOAD_FOLDER = "uploads"

DATABASE = "quotation_history.db"

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

QUOTATION_FOLDER = "quotations"

os.makedirs(QUOTATION_FOLDER, exist_ok=True)

# ==========================================================
# Database
# ==========================================================

def init_db():

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    CREATE TABLE IF NOT EXISTS uploads(

        id TEXT PRIMARY KEY,

        filename TEXT,

        filetype TEXT,

        extraction_method TEXT,

        extracted_text TEXT,

        structured_data TEXT,

        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP

    )

    """)

    cursor.execute("""

    CREATE TABLE IF NOT EXISTS quotations(

        quotation_number TEXT PRIMARY KEY,

        customer_name TEXT,

        subtotal REAL,

        tax REAL,

        grand_total REAL,

        status TEXT,

        quotation_json TEXT,

        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP

    )

    """)

    cursor.execute("""

    CREATE TABLE IF NOT EXISTS sales_orders(

        sales_order_number TEXT PRIMARY KEY,

        quotation_number TEXT,

        customer_name TEXT,

        sales_order_json TEXT,

        status TEXT,

        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP

    )

    """)

    cursor.execute("""

    CREATE TABLE IF NOT EXISTS negotiations(

        negotiation_id TEXT PRIMARY KEY,

        quotation_number TEXT,

        customer_name TEXT,

        assigned_to TEXT,

        reason TEXT,

        status TEXT,

        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP

    )

    """)

    conn.commit()

    conn.close()

init_db()
# ==========================================================
# Save Uploaded File
# ==========================================================

def save_upload(file: UploadFile):

    extension = Path(file.filename).suffix

    unique_name = f"{uuid.uuid4()}{extension}"

    filepath = os.path.join(
        UPLOAD_FOLDER,
        unique_name
    )

    with open(filepath, "wb") as buffer:

        shutil.copyfileobj(file.file, buffer)

    return filepath


# ==========================================================
# DOCX Extraction
# ==========================================================

def extract_docx(filepath):

    document = Document(filepath)

    text = ""

    for para in document.paragraphs:
        text += para.text + "\n"

    return text.strip()
# ==========================================================
# Email Extraction
# ==========================================================

def extract_email(filepath):

    with open(filepath, "rb") as fp:

        msg = BytesParser(policy=policy.default).parse(fp)

    body = ""

    if msg.is_multipart():

        for part in msg.walk():

            if part.get_content_type() == "text/plain":

                body += part.get_content()

    else:

        body = msg.get_content()

    return body.strip()
# ==========================================================
# Convert PDF Pages to Images
# ==========================================================

def pdf_to_images(pdf_path):

    document = fitz.open(pdf_path)

    images = []

    for page in document:

        pix = page.get_pixmap(dpi=250)

        img = Image.open(io.BytesIO(pix.tobytes("png")))

        images.append(img)

    document.close()

    return images
# ==========================================================
# Image to Base64
# ==========================================================

def image_to_base64(image):

    buffer = io.BytesIO()

    image.save(buffer, format="PNG")

    return base64.b64encode(buffer.getvalue()).decode("utf-8")
# ==========================================================
# GPT-4o Vision OCR
# ==========================================================

def extract_text_using_gpt4o(image):

    image_b64 = image_to_base64(image)

    response = client.chat.completions.create(

        model=OPENAI_MODEL,

        temperature=0,

        messages=[

            {

                "role": "user",

                "content": [

                    {

                        "type": "text",

                        "text": """
Read this document carefully.

Extract every visible word exactly.

Do NOT summarize.

Do NOT explain.

Return only the extracted text.
"""

                    },

                    {

                        "type": "image_url",

                        "image_url": {

                            "url": f"data:image/png;base64,{image_b64}"

                        }

                    }

                ]

            }

        ]

    )

    return response.choices[0].message.content


# ==========================================================
# AI Business Document Understanding
# ==========================================================

def understand_document(text):

    prompt = f"""
You are an SAP Sales Quote-to-Order AI Agent.

Your job is to understand CUSTOMER REQUESTS.

The uploaded document can be one of the following:

• Customer Email
• Request For Quotation (RFQ)
• Product Requirement Document
• Purchase Request
• Quotation
• Purchase Order
• Invoice

-----------------------------

Your Tasks

1. Identify the document type.

2. Extract the customer name.

3. Extract ONLY the products requested by the customer.

4. Extract requested quantities.

5. Extract requested delivery date (if available).

6. Extract any additional customer notes.

7. If any field is missing, return an empty string.

8. NEVER calculate prices.

9. NEVER calculate taxes.

10. NEVER calculate totals.

11. NEVER invent product names.

12. Return ONLY valid JSON.

-----------------------------

JSON FORMAT

{{
    "document_type": "",

    "customer_name": "",

    "requested_delivery_date": "",

    "currency": "",

    "items":
    [
        {{
            "description": "",
            "quantity": ""
        }}
    ],

    "notes":""
}}

-----------------------------

IMPORTANT

If the document is an Email or RFQ:

Extract ONLY the requested products.

Do NOT create quotation numbers.

Do NOT create invoice numbers.

Do NOT create purchase order numbers.

Do NOT calculate totals.

Do NOT calculate taxes.

Do NOT calculate prices.

Those values will be generated later by the SAP system.

-----------------------------

Document

{text}

"""

    response = client.chat.completions.create(

        model=OPENAI_MODEL,

        temperature=0,

        response_format={"type": "json_object"},

        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ]

    )

    return json.loads(
        response.choices[0].message.content
    )
# ==========================================================
# Load SAP Mock Data
# ==========================================================

def load_sap_mock_data():

    with open("sap_mock_data.json", "r") as file:

        return json.load(file)

# ==========================================================
# Sales Executives
# ==========================================================

sales_executives = [

    "John Smith",

    "David Miller",

    "Sarah Johnson"

]
# ==========================================================
# Customer Validation
# ==========================================================

def validate_customer(customer_name, sap_data):

    for customer in sap_data["customers"]:

        if customer["name"].lower() == customer_name.lower():
            if customer.get("status", "ACTIVE").upper() != "ACTIVE":
                return {
                    "status": "FAIL",
                    "reason": "Customer is not active in SAP."
                }

            return {
                "status": "PASS",
                "customer_id": customer["customer_id"],
                "credit_limit": customer["credit_limit"]
            }

    return {
        "status": "FAIL",
        "reason": "Customer not found"
    }
# ==========================================================
# Product Validation
# ==========================================================

def validate_products(items, sap_data):

    validation_results = []

    for item in items:

        found = False

        for product in sap_data["products"]:

            if item["description"].lower() in product["description"].lower() \
            or product["description"].lower() in item["description"].lower():

                found = True

                requested_qty = int(item["quantity"])

                available_stock = product["stock"]
                price = product.get("price")

                if price is None:

                    status = "PRICE NOT FOUND"

                elif available_stock is None or requested_qty <= available_stock:

                    status = "PASS"

                else:

                    status = "INSUFFICIENT STOCK"

                validated_item = {
                    "description": item["description"],
                    "requested_quantity": requested_qty,
                    "available_stock": available_stock,
                    "price": price,
                    "status": status
                }
                if SAP_B1_MODE == "service_layer":
                    validated_item["material_id"] = product.get("material_id")
                validation_results.append(validated_item)

                break

        if not found:

            validation_results.append({

                "description": item["description"],

                "status": "PRODUCT NOT FOUND"

            })

    return validation_results
# ==========================================================
# Overall Validation
# ==========================================================

def validate_document(structured_data):

    if SAP_B1_MODE == "service_layer":
        sap_data = get_sap_b1_client().get_business_data(
            structured_data["customer_name"],
            structured_data["items"]
        )
    else:
        sap_data = load_sap_mock_data()

    customer_result = validate_customer(

        structured_data["customer_name"],

        sap_data

    )

    product_result = validate_products(

        structured_data["items"],

        sap_data

    )

    overall_status = "APPROVED"

    if customer_result["status"] == "FAIL":

        overall_status = "REJECTED"

    for item in product_result:

        if item["status"] != "PASS":

            overall_status = "REJECTED"

            break

    return {

        "customer_validation": customer_result,

        "product_validation": product_result,

        "overall_status": overall_status

    }

# ==========================================================
# Generate Quotation
# ==========================================================

def generate_quotation(structured_data, validation_result):

    if validation_result["overall_status"] != "APPROVED":

        return {

            "status":"FAILED",

            "reason":"Validation Failed"

        }

    quotation_items=[]

    subtotal=0

    for item in validation_result["product_validation"]:

        qty=item["requested_quantity"]

        price=item["price"]

        amount=qty*price

        subtotal+=amount

        quotation_item = {
            "description":item["description"],
            "quantity":qty,
            "unit_price":price,
            "amount":amount
        }
        if SAP_B1_MODE == "service_layer":
            quotation_item["sap_item_code"] = item.get("material_id")
        quotation_items.append(quotation_item)

    # 18% GST for testing
    tax=round(subtotal*0.18,2)

    grand_total=round(subtotal+tax,2)

    quotation_number="QT"+str(uuid.uuid4())[:8].upper()

    currency = structured_data.get("currency")

    if not currency:
        currency = "USD"

    quotation={

        "quotation_number":quotation_number,

        "customer_name":structured_data["customer_name"],

        "currency": currency,

        "items":quotation_items,

        "subtotal":subtotal,

        "tax":tax,

        "grand_total":grand_total,

        "status":"PENDING APPROVAL"

    }

    if SAP_B1_MODE == "service_layer":
        quotation["sap_customer_code"] = validation_result["customer_validation"].get(
            "customer_id"
        )

    return quotation


# ==========================================================
# Check Duplicate Quotation
# ==========================================================

def check_duplicate_quotation(quotation):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    SELECT quotation_number, quotation_json

    FROM quotations

    WHERE customer_name=?

    """,(quotation["customer_name"],))

    rows = cursor.fetchall()

    conn.close()

    for row in rows:

        existing = json.loads(row[1])

        # Ignore SAP-only line metadata added after the Sales Quotation is created.
        item_fields = ("description", "quantity", "unit_price", "amount")
        existing_items = [
            {field: item.get(field) for field in item_fields}
            for item in existing["items"]
        ]
        new_items = [
            {field: item.get(field) for field in item_fields}
            for item in quotation["items"]
        ]
        if existing_items == new_items:

            return {

                "duplicate": True,

                "quotation_number": row[0]

            }

    return {

        "duplicate": False

    }
# ==========================================================
# Save Quotation
# ==========================================================

def save_quotation(quotation):

    conn=sqlite3.connect(DATABASE)

    cursor=conn.cursor()

    cursor.execute("""

    INSERT INTO quotations(

    quotation_number,

    customer_name,

    subtotal,

    tax,

    grand_total,

    status,

    quotation_json

    )

    VALUES(?,?,?,?,?,?,?)

    """,

    (

        quotation["quotation_number"],

        quotation["customer_name"],

        quotation["subtotal"],

        quotation["tax"],

        quotation["grand_total"],

        quotation["status"],

        json.dumps(quotation)

    ))

    conn.commit()

    conn.close()


# ==========================================================
# Generate Quotation PDF
# ==========================================================

def generate_quotation_pdf(quotation):

    filename = f"{quotation['quotation_number']}.pdf"

    filepath = os.path.join(
        QUOTATION_FOLDER,
        filename
    )

    doc = SimpleDocTemplate(filepath)

    styles = getSampleStyleSheet()

    elements = []

    elements.append(
        Paragraph("<b>SALES QUOTATION</b>", styles["Title"])
    )

    elements.append(
        Paragraph(
            f"<b>Quotation Number:</b> {quotation['quotation_number']}",
            styles["Normal"]
        )
    )

    if quotation.get("sap_document_number"):
        elements.append(
            Paragraph(
                f"<b>SAP B1 Quotation:</b> {quotation['sap_document_number']}",
                styles["Normal"]
            )
        )

    elements.append(
        Paragraph(
            f"<b>Customer:</b> {quotation['customer_name']}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Currency:</b> {quotation['currency']}",
            styles["Normal"]
        )
    )

    from reportlab.platypus import Spacer

    elements.append(Spacer(1, 15))

    table_data = [

        [

            "Description",

            "Qty",

            "Unit Price",

            "Amount"

        ]

    ]

    for item in quotation["items"]:

        table_data.append([

            item["description"],

            str(item["quantity"]),

            str(item["unit_price"]),

            str(item["amount"])

        ])

    table_data.append(["Subtotal", "", "", f"{quotation['subtotal']:.2f}"])
    tax_label = "Tax (18%)" if SAP_B1_MODE == "mock" else "Tax"
    table_data.append([tax_label, "", "", f"{quotation['tax']:.2f}"])
    table_data.append(["Grand Total", "", "", f"{quotation['grand_total']:.2f}"])

    table = Table(
        table_data,
        colWidths=[220, 50, 90, 90]
    )

    totals_start = len(table_data) - 3

    table.setStyle(TableStyle([

        ("BACKGROUND", (0,0), (-1,0), colors.lightgrey),

        # Draw grid ONLY for header + item rows
        ("GRID", (0,0), (-1, totals_start-1), 1, colors.black),

        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),

        ("ALIGN", (0,0), (-1,0), "LEFT"),

        ("ALIGN", (0,1), (0, totals_start-1), "LEFT"),      # Description
        ("ALIGN", (1,1), (2, totals_start-1), "CENTER"),    # Qty & Unit Price
        ("ALIGN", (3,1), (3, totals_start+2), "RIGHT"),     # Amount & Totals

        ("BOTTOMPADDING", (0,0), (-1,0), 8),

        # Merge first 3 columns for totals
        ("SPAN", (0, totals_start), (2, totals_start)),
        ("SPAN", (0, totals_start+1), (2, totals_start+1)),
        ("SPAN", (0, totals_start+2), (2, totals_start+2)),

        ("ALIGN", (0, totals_start), (2, totals_start+2), "LEFT"),
        ("ALIGN", (3, totals_start), (3, totals_start+2), "RIGHT"),

        ("FONTNAME", (0, totals_start), (-1, totals_start+2), "Helvetica-Bold"),
        ("BACKGROUND", (0, totals_start), (-1, totals_start+2), colors.whitesmoke),

        # Horizontal lines only
        ("LINEABOVE", (0, totals_start), (-1, totals_start), 1, colors.black),
        ("LINEBELOW", (0, totals_start+2), (-1, totals_start+2), 1, colors.black),

    ]))

    elements.append(table)

    

    doc.build(elements)

    return filepath

def generate_sales_order_pdf(sales_order):

    filename = f"{sales_order['sales_order_number']}.pdf"

    filepath = os.path.join(
        QUOTATION_FOLDER,
        filename
    )

    doc = SimpleDocTemplate(filepath)

    styles = getSampleStyleSheet()

    elements = []

    elements.append(
        Paragraph("<b>SALES ORDER</b>", styles["Title"])
    )

    elements.append(
        Paragraph(
            f"<b>Sales Order Number:</b> {sales_order['sales_order_number']}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Quotation Number:</b> {sales_order['quotation_number']}",
            styles["Normal"]
        )
    )

    if sales_order.get("sap_document_number"):
        elements.append(
            Paragraph(
                f"<b>SAP B1 Sales Order:</b> {sales_order['sap_document_number']}",
                styles["Normal"]
            )
        )

    elements.append(
        Paragraph(
            f"<b>Customer:</b> {sales_order['customer_name']}",
            styles["Normal"]
        )
    )

    elements.append(
        Paragraph(
            f"<b>Currency:</b> {sales_order['currency']}",
            styles["Normal"]
        )
    )

    from reportlab.platypus import Spacer

    elements.append(Spacer(1, 15))

    table_data = [["Description","Qty","Unit Price","Amount"]]

    for item in sales_order["items"]:

        table_data.append([

            item["description"],

            str(item["quantity"]),

            str(item["unit_price"]),

            str(item["amount"])

        ])
    table_data.append(["Subtotal", "", "", f"{sales_order['subtotal']:.2f}"])
    tax_label = "Tax (18%)" if SAP_B1_MODE == "mock" else "Tax"
    table_data.append([tax_label, "", "", f"{sales_order['tax']:.2f}"])
    table_data.append(["Grand Total", "", "", f"{sales_order['grand_total']:.2f}"])

    table = Table(
        table_data,
        colWidths=[220, 50, 90, 90]
    )

    totals_start = len(table_data) - 3

    table.setStyle(TableStyle([

        ("BACKGROUND", (0,0), (-1,0), colors.lightgrey),

        # Draw grid ONLY for header + item rows
        ("GRID", (0,0), (-1, totals_start-1), 1, colors.black),

        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),

        ("ALIGN", (0,0), (-1,0), "LEFT"),

        ("ALIGN", (0,1), (0, totals_start-1), "LEFT"),      # Description
        ("ALIGN", (1,1), (2, totals_start-1), "CENTER"),    # Qty & Unit Price
        ("ALIGN", (3,1), (3, totals_start+2), "RIGHT"),     # Amount & Totals

        ("BOTTOMPADDING", (0,0), (-1,0), 8),

        # Merge first 3 columns for totals
        ("SPAN", (0, totals_start), (2, totals_start)),
        ("SPAN", (0, totals_start+1), (2, totals_start+1)),
        ("SPAN", (0, totals_start+2), (2, totals_start+2)),

        ("ALIGN", (0, totals_start), (2, totals_start+2), "LEFT"),
        ("ALIGN", (3, totals_start), (3, totals_start+2), "RIGHT"),

        ("FONTNAME", (0, totals_start), (-1, totals_start+2), "Helvetica-Bold"),

        ("BACKGROUND", (0, totals_start), (-1, totals_start+2), colors.whitesmoke),

        # Horizontal lines only
        ("LINEABOVE", (0, totals_start), (-1, totals_start), 1, colors.black),
        ("LINEBELOW", (0, totals_start+2), (-1, totals_start+2), 1, colors.black),

    ]))

    elements.append(table)


    doc.build(elements)

    return filepath
# ==========================================================
# Common Business Processing
# ==========================================================

def process_business_document(text):

    # AI understands the document
    structured_data = understand_document(text)

    # Validate against SAP Mock Data
    validation_result = validate_document(structured_data)

    # Generate quotation
    quotation = generate_quotation(
        structured_data,
        validation_result
    )

    quotation_pdf = None

    # Stop if validation failed
    if quotation.get("status") == "FAILED":

        return {

            "status": "VALIDATION_FAILED",

            "message": "SAP validation failed.",

            "structured_data": structured_data,

            "sap_validation": validation_result,

            "quotation": quotation,

            "quotation_pdf": None

        }

    # Check duplicate quotation
    duplicate = check_duplicate_quotation(quotation)

    if duplicate["duplicate"]:

        return {

            "status": "DUPLICATE",

            "message": "Quotation already exists.",

            "quotation_number": duplicate["quotation_number"],

            "structured_data": structured_data,

            "sap_validation": validation_result,

            "quotation": quotation,

            "quotation_pdf": None

        }

    if SAP_B1_MODE == "service_layer":
        sap_document = get_sap_b1_client().create_sales_quotation(quotation)
        sap_lines = sap_document.get("DocumentLines", [])
        for index, item in enumerate(quotation["items"]):
            if index < len(sap_lines):
                sap_line = sap_lines[index]
                item["sap_line_number"] = sap_line.get("LineNum", index)
                item["unit_price"] = float(
                    sap_line.get("UnitPrice", item["unit_price"])
                )
                item["amount"] = float(
                    sap_line.get(
                        "LineTotal",
                        item["quantity"] * item["unit_price"]
                    )
                )

        sap_tax = float(sap_document.get("VatSum", 0))
        sap_total = float(sap_document.get("DocTotal", 0))
        quotation.update({
            "sap_docentry": sap_document["DocEntry"],
            "sap_document_number": str(sap_document["DocNum"]),
            "currency": sap_document.get("DocCurrency") or quotation["currency"],
            "subtotal": round(sap_total - sap_tax, 2),
            "tax": round(sap_tax, 2),
            "grand_total": round(sap_total, 2),
        })

    # Save quotation
    save_quotation(quotation)

    # Generate PDF
    quotation_pdf = generate_quotation_pdf(quotation)

    return {

        "status": "SUCCESS",

        "message": "Quotation generated successfully.",

        "structured_data": structured_data,

        "sap_validation": validation_result,

        "quotation": quotation,

        "quotation_pdf": quotation_pdf

    }
# ==========================================================
# Create Sales Order
# ==========================================================

import secrets

def create_sales_order(quotation):

    if SAP_B1_MODE == "service_layer":
        sap_document = get_sap_b1_client().create_sales_order(quotation)
        sap_tax = float(sap_document.get("VatSum", 0))
        sap_total = float(sap_document.get("DocTotal", 0))
        return {
            "sales_order_number": str(sap_document["DocNum"]),
            "sap_document_number": str(sap_document["DocNum"]),
            "sap_docentry": sap_document["DocEntry"],
            "quotation_number": quotation["quotation_number"],
            "customer_name": quotation["customer_name"],
            "currency": sap_document.get("DocCurrency") or quotation["currency"],
            "items": quotation["items"],
            "subtotal": round(sap_total - sap_tax, 2),
            "tax": round(sap_tax, 2),
            "grand_total": round(sap_total, 2),
            "status": "CREATED"
        }

    return {

        "sales_order_number": "SO" + secrets.token_hex(4).upper(),

        "quotation_number": quotation["quotation_number"],

        "customer_name": quotation["customer_name"],

        "currency": quotation["currency"],

        "items": quotation["items"],

        "subtotal": quotation["subtotal"],

        "tax": quotation["tax"],

        "grand_total": quotation["grand_total"],

        "status": "CREATED"

    }
# ==========================================================
# Save Sales Order
# ==========================================================

def save_sales_order(order):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    INSERT INTO sales_orders(

        sales_order_number,

        quotation_number,

        customer_name,

        sales_order_json,

        status,

        created_at

    )

    VALUES(?,?,?,?,?,?)

    """,

    (

        order["sales_order_number"],

        order["quotation_number"],

        order["customer_name"],

        json.dumps(order),

        order["status"],

        datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    ))

    conn.commit()

    conn.close()


def update_quotation_status(quotation_number, status):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

        SELECT quotation_json

        FROM quotations

        WHERE quotation_number=?

    """, (quotation_number,))

    row = cursor.fetchone()

    if row is None:

        conn.close()

        return

    quotation = json.loads(row[0])

    quotation["status"] = status

    cursor.execute("""

        UPDATE quotations

        SET

            status=?,

            quotation_json=?

        WHERE quotation_number=?

    """, (

        status,

        json.dumps(quotation),

        quotation_number

    ))

    conn.commit()

    conn.close()


def create_rejection_record(quotation_number, customer_name, reason):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

        CREATE TABLE IF NOT EXISTS rejected_quotations(

            quotation_number TEXT PRIMARY KEY,

            customer_name TEXT,

            reason TEXT,

            rejected_at TIMESTAMP

        )

    """)

    cursor.execute("""

        INSERT OR REPLACE INTO rejected_quotations

        VALUES(?,?,?,?)

    """,

    (

        quotation_number,

        customer_name,

        reason,

        datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    ))

    conn.commit()

    conn.close()



# ==========================================================
# Create Negotiation
# ==========================================================

def create_negotiation(quotation_number, customer_name, reason):

    assigned_person = random.choice(sales_executives)

    negotiation = {

        "negotiation_id": "NEG" + str(uuid.uuid4())[:8].upper(),

        "quotation_number": quotation_number,

        "customer_name": customer_name,

        "assigned_to": assigned_person,

        "reason": reason,

        "status": "OPEN"

    }

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    INSERT INTO negotiations(

    negotiation_id,

    quotation_number,

    customer_name,

    assigned_to,

    reason,

    status

    )

    VALUES(?,?,?,?,?,?)

    """,(

        negotiation["negotiation_id"],

        negotiation["quotation_number"],

        negotiation["customer_name"],

        negotiation["assigned_to"],

        negotiation["reason"],

        negotiation["status"]

    ))

    conn.commit()

    conn.close()

    return negotiation

# ==========================================================
# PDF Extraction
# ==========================================================

def extract_pdf(filepath):

    extracted = ""

    try:

        with open(filepath, "rb") as pdf:

            reader = PyPDF2.PdfReader(pdf)

            for page in reader.pages:

                txt = page.extract_text()

                if txt:
                    extracted += txt + "\n"

    except Exception:

        extracted = ""

    if len(extracted.strip()) > 50:

        return extracted.strip(), "PyPDF2"

    print("Scanned PDF detected... Using GPT-4o Vision")

    images = pdf_to_images(filepath)

    text = ""

    for image in images:

        text += extract_text_using_gpt4o(image)

        text += "\n"

    return text.strip(), "GPT-4o Vision"
# ==========================================================
# Image Extraction
# ==========================================================

def extract_image(filepath):

    image = Image.open(filepath)

    return extract_text_using_gpt4o(image)



def get_access_token():

    authority = f"https://login.microsoftonline.com/{TENANT_ID}"

    app = ConfidentialClientApplication(

        CLIENT_ID,

        authority=authority,

        client_credential=CLIENT_SECRET

    )

    token = app.acquire_token_for_client(

        scopes=["https://graph.microsoft.com/.default"]

    )

    if "access_token" not in token:

        raise Exception(token)

    return token["access_token"]

def fetch_unread_emails():

    access_token = get_access_token()

    headers = {

        "Authorization": f"Bearer {access_token}"

    }

    url = (

        f"https://graph.microsoft.com/v1.0/users/{EMAIL_USER}"

        "/mailFolders/Inbox/messages"

        "?$filter=isRead eq false"

        "&$top=10"

    )

    response = requests.get(

        url,

        headers=headers

    )

    response.raise_for_status()

    return response.json()

def send_quotation_email(to_email,
                         quotation,
                         pdf_path):

    access_token = get_access_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    subject = f"Quotation {quotation['quotation_number']}"

    with open(pdf_path,"rb") as f:

        pdf_bytes = base64.b64encode(
            f.read()
        ).decode("utf-8")

    body = f"""
    Dear Customer,

    Thank you for contacting us.

    Your quotation has been generated successfully.

    Quotation Number:
    {quotation['quotation_number']}

    Customer:
    {quotation['customer_name']}

    Subtotal:
    {quotation['subtotal']} {quotation['currency']}

    Tax:
    {quotation['tax']} {quotation['currency']}

    Grand Total:
    {quotation['grand_total']} {quotation['currency']}

    The quotation PDF is attached for your reference.

    To continue, simply reply to this email with:

    • Approved
    • Proceed
    • Accepted

    If you would like to negotiate the price, simply reply with your comments.

    If you do not wish to proceed, reply with:
    Rejected

    Regards,

    AI Sales Agent
    """

    message = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "Text",
                "content": body
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": to_email
                    }
                }
            ],
            "attachments":[
            {
                "@odata.type":"#microsoft.graph.fileAttachment",
                "name":os.path.basename(pdf_path),
                "contentType":"application/pdf",
                "contentBytes":pdf_bytes
            }
        ],
        },
        "saveToSentItems": True
    }

    url = f"https://graph.microsoft.com/v1.0/users/{EMAIL_USER}/sendMail"

    response = requests.post(
        url,
        headers=headers,
        json=message
    )

    response.raise_for_status()

    return True

def send_sales_order_email(
    to_email,
    sales_order,
    pdf_path
):

    access_token = get_access_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    subject = f"Sales Order {sales_order['sales_order_number']} Created"

    with open(pdf_path,"rb") as f:

        pdf_bytes = base64.b64encode(
            f.read()
        ).decode("utf-8")

    body = f"""
Dear Customer,

Thank you for confirming your quotation.

Your Sales Order has been created successfully.

Sales Order Number :
{sales_order['sales_order_number']}

Quotation Number :
{sales_order['quotation_number']}

Customer :
{sales_order['customer_name']}

Total Amount :
{sales_order['grand_total']} {sales_order['currency']}

Status :
{sales_order['status']}

Your order has now entered the fulfillment process.

Thank you for choosing us.

Regards,

AI Sales Agent
"""

    email = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "Text",
                "content": body
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": to_email
                    }
                }
            ],
            "attachments":[
            {
                "@odata.type":"#microsoft.graph.fileAttachment",
                "name":os.path.basename(pdf_path),
                "contentType":"application/pdf",
                "contentBytes":pdf_bytes
            }
        ],
        },
        "saveToSentItems": True
    }

    response = requests.post(
        f"https://graph.microsoft.com/v1.0/users/{EMAIL_USER}/sendMail",
        headers=headers,
        json=email
    )

    response.raise_for_status()

    return True

def send_status_email(to_email, subject, body):

    access_token = get_access_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    email = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "Text",
                "content": body
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": to_email
                    }
                }
            ]
        },
        "saveToSentItems": True
    }

    response = requests.post(
        f"https://graph.microsoft.com/v1.0/users/{EMAIL_USER}/sendMail",
        headers=headers,
        json=email
    )

    response.raise_for_status()

    return True
def is_business_email(email):

    subject = email.get("subject", "").lower()

    body = email.get("body", {}).get("content", "").lower()

    keywords = [
        "quotation",
        "quote",
        "purchase",
        "order",
        "requirement",
        "rfq",
        "request for quotation"
    ]

    return any(keyword in subject or keyword in body for keyword in keywords)

def classify_email(email_text):
    """
    Uses GPT to classify whether an email is a quotation request
    or just a normal email.
    """

    prompt = f"""
You are an AI Email Classifier.

Your job is to classify emails into one of ONLY these categories.

1. BUSINESS_QUOTATION
   - Customer is requesting a quotation.
   - Customer wants pricing.
   - Customer wants to purchase products.
   - Customer requests an RFQ.
   - Customer asks for product cost.
   - Customer asks for availability before buying.

2. NON_BUSINESS
   - Timesheet reminders
   - Meeting invitations
   - Holiday notifications
   - Password reset emails
   - Greetings
   - Internal company mails
   - HR mails
   - Newsletters
   - Promotional emails

IMPORTANT RULES

Return ONLY ONE WORD.

Either

BUSINESS_QUOTATION

or

NON_BUSINESS

Do not explain anything.

Email:

{email_text}
"""

    response = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {
                "role": "system",
                "content": "You are an AI Email Classifier."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0
    )

    return response.choices[0].message.content.strip()

def mark_email_as_read(message_id):

    access_token = get_access_token()

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    url = f"https://graph.microsoft.com/v1.0/users/{EMAIL_USER}/messages/{message_id}"

    body = {
        "isRead": True
    }

    response = requests.patch(
        url,
        headers=headers,
        json=body
    )

    response.raise_for_status()

    return True

def classify_customer_reply(reply_text):

    prompt = f"""
You are an AI assistant.

Classify the customer's reply into ONLY one of these:

APPROVED
NEGOTIATION
REJECTED
OTHER

APPROVED examples:
- Approved
- Proceed
- Accepted
- Looks good
- Go ahead
- We accept the quotation
- Please create the order

NEGOTIATION examples:
- Need discount
- Price is high
- Can you reduce the price
- Better pricing
- Revise quotation
- Can you offer a lower price

REJECTED examples:
- We are not interested
- Reject
- We don't want to proceed
- Cancel the quotation
- Not required anymore
- We have decided not to purchase
- We are rejecting this quotation

Return ONLY one word.

Customer Reply:

{reply_text}
"""

    response = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {
                "role": "system",
                "content": "You classify customer replies."
            },
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0
    )

    return response.choices[0].message.content.strip()

def extract_quotation_number(subject):

    """
    Extract quotation number from email subject.

    Example:
    Re: Quotation QTC6DA4322

    Returns:
    QTC6DA4322
    """

    pattern = r'QT[A-Z0-9]+'

    match = re.search(pattern, subject)

    if match:
        return match.group(0)

    return None

def get_quotation_by_number(quotation_number):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

        SELECT quotation_json

        FROM quotations

        WHERE quotation_number=?

    """, (quotation_number,))

    row = cursor.fetchone()

    conn.close()

    if row is None:
        return None

    return json.loads(row[0])

def process_new_request(email):

    email_text = email["body"]["content"]

    result = process_business_document(email_text)

    if result["status"] != "SUCCESS":
        return result

    customer_email = email["from"]["emailAddress"]["address"]

    send_quotation_email(

        customer_email,

        result["quotation"],

        result["quotation_pdf"]

    )

    mark_email_as_read(email["id"])

    return {

        "type": "NEW_REQUEST",

        "status": "SUCCESS",

        "customer_email": customer_email,

        **result

    }

def sales_order_exists(quotation_number):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

        SELECT sales_order_number

        FROM sales_orders

        WHERE quotation_number=?

    """,(quotation_number,))

    row = cursor.fetchone()

    conn.close()

    return row is not None


def process_reply(email):

    subject = email["subject"]

    quotation_number = extract_quotation_number(subject)

    if quotation_number is None:

        return {

            "type": "REPLY",

            "status": "FAILED",

            "message": "Quotation number not found."

        }

    quotation = get_quotation_by_number(
        quotation_number
    )

    if quotation is None:

        return {

            "type": "REPLY",

            "status": "FAILED",

            "message": "Quotation not found."

        }

    if quotation["status"] == "REJECTED":

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Quotation {quotation['quotation_number']} Already Closed",

            f"""
    Dear {quotation['customer_name']},

    This quotation has already been rejected and closed.

    Quotation Number:
    {quotation['quotation_number']}

    No further actions can be performed on this quotation.

    If you have a new requirement, please submit a new quotation request.

    Regards,

    AI Sales Agent
    """

        )

        mark_email_as_read(email["id"])

        return {

            "type":"REPLY",

            "status":"FAILED",

            "message":"Quotation already rejected."

        }

    if quotation["status"] == "ORDER_CREATED":

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Sales Order Already Created - {quotation['quotation_number']}",

            f"""
    Dear {quotation['customer_name']},

    Your Sales Order has already been created for this quotation.

    Quotation Number:
    {quotation['quotation_number']}

    Since the Sales Order has already been created, no further modifications or negotiations can be performed on this quotation.

    If you need any changes, please contact our sales team or submit a new quotation request.

    Regards,

    AI Sales Agent
    """

        )

        mark_email_as_read(email["id"])

        return {

            "type":"REPLY",

            "status":"FAILED",

            "message":"Sales Order already created."

        }

    if quotation["status"] == "NEGOTIATION":

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Negotiation In Progress - {quotation['quotation_number']}",

            f"""
    Dear {quotation['customer_name']},

    Your quotation is already under negotiation.

    Our assigned sales executive is currently reviewing your request.

    You will receive an update shortly.

    Regards,

    AI Sales Agent
    """

        )

        mark_email_as_read(email["id"])

        return {

            "type":"REPLY",

            "status":"FAILED",

            "message":"Quotation already under negotiation."

        }

    body = email["body"]["content"]

    reply = classify_customer_reply(body)

    if reply == "REJECTED":

        create_rejection_record(
            quotation["quotation_number"],
            quotation["customer_name"],
            "Customer rejected the quotation"
        )

        update_quotation_status(
            quotation["quotation_number"],
            "REJECTED"
        )

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Quotation {quotation['quotation_number']} Rejected",

            f"""
        Dear {quotation['customer_name']},

        Thank you for your response.

        We have received your decision to reject the quotation.

        Quotation Number:
        {quotation['quotation_number']}

        The quotation has now been closed.

        Thank you for considering our services.

        Regards,

        AI Sales Agent
        """
        )

        mark_email_as_read(email["id"])

        return {

            "type":"REPLY",

            "status":"REJECTED",

            "quotation_number":quotation["quotation_number"]

        }

    if reply == "NEGOTIATION":

        negotiation = create_negotiation(

            quotation["quotation_number"],

            quotation["customer_name"],

            body

        )

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Negotiation Request Received - {quotation['quotation_number']}",

            f"""
        Dear {quotation['customer_name']},

        Thank you for your response.

        We have received your negotiation request.

        Quotation Number:
        {quotation['quotation_number']}

        Assigned Sales Executive:
        {negotiation['assigned_to']}

        Our sales executive will contact you shortly to discuss your request.

        Regards,

        AI Sales Agent
        """
        )

        update_quotation_status(

            quotation["quotation_number"],

            "NEGOTIATION"

        )

        mark_email_as_read(email["id"])

        return {

            "type": "REPLY",

            "status": "NEGOTIATION",

            "quotation_number": quotation["quotation_number"],

            "assigned_to": negotiation["assigned_to"],

            "negotiation_id": negotiation["negotiation_id"],

            "message": "Negotiation request created successfully."

        }

    if reply != "APPROVED":

        mark_email_as_read(email["id"])

        return {

            "type": "REPLY",

            "status": "IGNORED"

        }

    if sales_order_exists(quotation["quotation_number"]):

        customer_email = email["from"]["emailAddress"]["address"]

        send_status_email(

            customer_email,

            f"Sales Order Already Exists - {quotation['quotation_number']}",

            f"""
    Dear {quotation['customer_name']},

    A Sales Order has already been created for this quotation.

    Quotation Number:
    {quotation['quotation_number']}

    No further processing can be performed for this quotation.

    If you have a new requirement, please submit a new quotation request.

    Regards,

    AI Sales Agent
    """

        )

        mark_email_as_read(email["id"])

        return {

            "type":"REPLY",

            "status":"DUPLICATE_SALES_ORDER",

            "message":"Sales Order already exists."

        }

    sales_order = create_sales_order(
        quotation
    )

    sales_order_pdf = generate_sales_order_pdf(
        sales_order
    )

    save_sales_order(
        sales_order
    )

    update_quotation_status(

        quotation["quotation_number"],

        "ORDER_CREATED"

    )

    mark_email_as_read(email["id"])

    customer_email = email["from"]["emailAddress"]["address"]

    try:
        send_sales_order_email(

            customer_email,

            sales_order,

            sales_order_pdf

        )
    except Exception as e:
        print("Sales Order Email Failed:", e)


    return {

        "type": "REPLY",

        "status": "SUCCESS",

        "sales_order": sales_order

    }

def process_email(email):

    subject = email["subject"]

    body = email["body"]["content"]

    quotation_number = extract_quotation_number(subject)

    if quotation_number:

        return process_reply(email)

    classification = classify_email(body)

    if classification != "BUSINESS_QUOTATION":

        mark_email_as_read(email["id"])

        return {

            "type": "OTHER",

            "status": "IGNORED",

            "subject": subject

        }

    return process_new_request(email)

def monitor_mailbox():

    print("===================================")
    print("Email Monitoring Agent Started...")
    print("===================================")

    while True:

        try:

            emails = fetch_unread_emails()

            if len(emails.get("value", [])) > 0:

                print(f"\nFound {len(emails['value'])} unread email(s)\n")

            for email in emails.get("value", []):

                try:

                    result = process_email(email)

                    print(result)

                except Exception as e:

                    print("Error Processing Email :", e)

            time.sleep(20)

        except Exception as e:

            print("Mailbox Error :", e)

            time.sleep(20)

mail_monitor_thread = threading.Thread(
    target=monitor_mailbox,
    daemon=True
)



@app.on_event("startup")
def startup_event():

    print("Starting Email Monitoring Service...")

    if not mail_monitor_thread.is_alive():

        mail_monitor_thread.start()


@app.on_event("shutdown")
def shutdown_event():
    if _sap_b1_client is not None:
        _sap_b1_client.close()


# ==========================================================
# Home API
# ==========================================================

@app.get("/")
def home():

    return {
        "agent": "Email → Quotation → Order AI Agent",
        "status": "Running",
        "model": OPENAI_MODEL
    }

# ==========================================================
# Fetch Emails API
# ==========================================================
@app.get("/fetch-emails")

def fetch_emails():

    emails = fetch_unread_emails()

    return emails


# ==========================================================
# Process Emails API
# ==========================================================
@app.post("/process-emails")
def process_emails():

    emails = fetch_unread_emails()

    processed = []

    for email in emails.get("value", []):

        email_text = email["body"]["content"]

        classification = classify_email(email_text)

        if classification != "BUSINESS_QUOTATION":

            processed.append({
                "subject": email["subject"],
                "status": "IGNORED",
                "reason": "Non-business email"
            })

            continue

        # Existing AI Logic
        result = process_business_document(email_text)

        if result["status"] == "SUCCESS":

            customer_email = email["from"]["emailAddress"]["address"]

            send_quotation_email(
                customer_email,
                result["quotation"],
                result["quotation_pdf"]
            )
        mark_email_as_read(email["id"])

        if result["status"] == "DUPLICATE":

            processed.append({

                "subject": email["subject"],

                "status":"DUPLICATE",

                "quotation_number": result["quotation_number"]

            })

            continue
        processed.append({

            "subject": email["subject"],

            "status": result["status"],

            "message": result["message"],

            "email_sent": True,

            "customer_email": customer_email,

            "structured_data": result["structured_data"],

            "sap_validation": result["sap_validation"],

            "quotation": result["quotation"],

            "quotation_pdf": result["quotation_pdf"]

        })

    return {
        "processed_emails": processed
    }


# ==========================================================
# Process Customer Replies API
# ==========================================================
@app.post("/process-replies")
def process_replies():

    emails = fetch_unread_emails()

    processed = []

    for email in emails.get("value", []):

        body = email["body"]["content"]

        reply_type = classify_customer_reply(body)

        if reply_type == "APPROVED":

            subject = email["subject"]

            quotation_number = extract_quotation_number(subject)

            if quotation_number is None:

                continue

            quotation = get_quotation_by_number(
                quotation_number
            )

            if quotation is None:

                continue

            if sales_order_exists(quotation_number):
                processed.append({
                    "customer": quotation["customer_name"],
                    "reply": "APPROVED",
                    "status": "DUPLICATE_SALES_ORDER"
                })
                continue

            sales_order = create_sales_order(quotation)

            save_sales_order(sales_order)
            update_quotation_status(quotation_number, "ORDER_CREATED")

            processed.append({

                "customer": quotation["customer_name"],

                "reply": "APPROVED",

                "sales_order": sales_order

            })

        elif reply_type == "NEGOTIATION":

            processed.append({

                "customer": email["from"]["emailAddress"]["address"],

                "reply": "NEGOTIATION",

                "message": "Sales negotiation required."

            })

    return {

        "processed_replies": processed

    }
# ==========================================================
# Upload API
# ==========================================================

@app.post("/upload")
async def upload_document(file: UploadFile = File(...)):

    extension = Path(file.filename).suffix.lower()

    supported = [
        ".pdf",
        ".docx",
        ".eml",
        ".png",
        ".jpg",
        ".jpeg"
    ]

    if extension not in supported:

        raise HTTPException(
            status_code=400,
            detail="Supported formats: PDF, DOCX, EML, PNG, JPG, JPEG"
        )

    filepath = save_upload(file)

    extracted_text = ""
    method = ""

    try:

        if extension == ".pdf":

            extracted_text, method = extract_pdf(filepath)

        elif extension == ".docx":

            extracted_text = extract_docx(filepath)

            method = "DOCX"

        elif extension == ".eml":

            extracted_text = extract_email(filepath)

            method = "EML"

        elif extension in [".png", ".jpg", ".jpeg"]:

            extracted_text = extract_image(filepath)

            method = "GPT-4o Vision"

    except Exception as e:

        raise HTTPException(
            status_code=500,
            detail=str(e)
        )

    upload_id = str(uuid.uuid4())

    result = process_business_document(extracted_text)

    # Save upload history
    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    INSERT INTO uploads
    (
    id,
    filename,
    filetype,
    extraction_method,
    extracted_text,
    structured_data
    )

    VALUES(?,?,?,?,?,?)

    """,

    (

    upload_id,

    file.filename,

    extension,

    method,

    extracted_text,

    json.dumps(result["structured_data"])

    ))

    conn.commit()

    conn.close()

    return {

        "upload_id": upload_id,

        "filename": file.filename,

        **result

    }



# ==========================================================
# Get Upload Details
# ==========================================================

@app.get("/upload/{upload_id}")
def get_upload(upload_id: str):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute(

        """
        SELECT
        id,
        filename,
        filetype,
        extraction_method,
        extracted_text,
        structured_data,
        created_at
        FROM uploads
        WHERE id=?
        """,

        (upload_id,)

    )

    row = cursor.fetchone()

    conn.close()

    if row is None:

        raise HTTPException(
            status_code=404,
            detail="Upload not found"
        )

    return {

        "upload_id": row[0],

        "filename": row[1],

        "filetype": row[2],

        "extraction_method": row[3],

        "extracted_text": row[4],

        "structured_data": json.loads(row[5]),

        "created_at": row[6]

    }





# ==========================================================
# Approve Quotation
# ==========================================================

@app.post("/approve/{quotation_number}")

def approve_quotation(quotation_number: str):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    # Get quotation JSON
    cursor.execute("""

    SELECT quotation_json

    FROM quotations

    WHERE quotation_number=?

    """, (quotation_number,))

    row = cursor.fetchone()

    if row is None:

        conn.close()

        raise HTTPException(

            status_code=404,

            detail="Quotation not found"

        )

    # Convert JSON string to Python dictionary
    quotation = json.loads(row[0])

    # Update quotation status
    quotation["status"] = "APPROVED"

    # Save both database column and JSON
    cursor.execute("""

    UPDATE quotations

    SET

        status=?,

        quotation_json=?

    WHERE quotation_number=?

    """,

    (

        "APPROVED",

        json.dumps(quotation),

        quotation_number

    ))

    conn.commit()

    conn.close()

    return {

        "quotation_number": quotation_number,

        "status": "APPROVED",

        "message": "Quotation Approved Successfully"

    }
# ==========================================================
# Create Sales Order
# ==========================================================

@app.post("/create-sales-order/{quotation_number}")

def create_sales_order_api(quotation_number: str):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    SELECT quotation_json,status

    FROM quotations

    WHERE quotation_number=?

    """,(quotation_number,))

    row = cursor.fetchone()

    conn.close()

    if row is None:

        raise HTTPException(

            status_code=404,

            detail="Quotation not found"

        )

    if row[1] != "APPROVED":

        raise HTTPException(

            status_code=400,

            detail="Quotation must be APPROVED before creating Sales Order."

        )

    if sales_order_exists(quotation_number):
        raise HTTPException(
            status_code=409,
            detail="A Sales Order already exists for this quotation."
        )

    quotation = json.loads(row[0])

    order = create_sales_order(quotation)

    save_sales_order(order)
    update_quotation_status(quotation_number, "ORDER_CREATED")

    return order

# ==========================================================
# Get Sales Orders
# ==========================================================

@app.get("/sales-orders")

def get_sales_orders():

    conn = sqlite3.connect(DATABASE)

    conn.row_factory = sqlite3.Row

    cursor = conn.cursor()

    cursor.execute("""

    SELECT

    sales_order_number,

    quotation_number,

    customer_name,

    status,

    created_at

    FROM sales_orders

    ORDER BY created_at DESC

    """)

    rows = cursor.fetchall()

    conn.close()

    return [dict(row) for row in rows]
    
# ==========================================================
# Reject Quotation
# ==========================================================

@app.post("/reject/{quotation_number}")

def reject_quotation(quotation_number: str):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    SELECT quotation_json

    FROM quotations

    WHERE quotation_number=?

    """, (quotation_number,))

    row = cursor.fetchone()

    if row is None:

        conn.close()

        raise HTTPException(

            status_code=404,

            detail="Quotation not found"

        )

    quotation = json.loads(row[0])

    quotation["status"] = "REJECTED"

    cursor.execute("""

    UPDATE quotations

    SET

        status=?,

        quotation_json=?

    WHERE quotation_number=?

    """,

    (

        "REJECTED",

        json.dumps(quotation),

        quotation_number

    ))

    conn.commit()

    conn.close()

    return {

        "quotation_number": quotation_number,

        "status": "REJECTED",

        "message": "Quotation Rejected Successfully"

    }


# ==========================================================
# Request Negotiation
# ==========================================================

@app.post("/request-negotiation/{quotation_number}")

def request_negotiation(

    quotation_number: str,

    reason: str = "Customer requested price negotiation"

):

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    SELECT quotation_json

    FROM quotations

    WHERE quotation_number=?

    """,(quotation_number,))

    row = cursor.fetchone()

    conn.close()

    if row is None:

        raise HTTPException(

            status_code=404,

            detail="Quotation not found"

        )

    quotation = json.loads(row[0])

    quotation["status"] = "NEGOTIATION"

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute("""

    UPDATE quotations

    SET

    status=?,

    quotation_json=?

    WHERE quotation_number=?

    """,(

        "NEGOTIATION",

        json.dumps(quotation),

        quotation_number

    ))

    conn.commit()

    conn.close()

    negotiation = create_negotiation(

        quotation_number,

        quotation["customer_name"],

        reason

    )

    return {

        "message":"Negotiation request created successfully",

        "quotation_number":quotation_number,

        "status":"NEGOTIATION",

        "assigned_to":negotiation["assigned_to"],

        "reason":reason

    }

# ==========================================================
# Get Negotiations
# ==========================================================

@app.get("/negotiations")

def get_negotiations():

    conn = sqlite3.connect(DATABASE)

    conn.row_factory = sqlite3.Row

    cursor = conn.cursor()

    cursor.execute("""

    SELECT *

    FROM negotiations

    ORDER BY created_at DESC

    """)

    rows = cursor.fetchall()

    conn.close()

    return [dict(row) for row in rows]

# ==========================================================
# Dashboard
# ==========================================================

@app.get("/dashboard")
def dashboard():

    conn = sqlite3.connect(DATABASE)

    cursor = conn.cursor()

    cursor.execute(

        "SELECT COUNT(*) FROM uploads"

    )

    total_uploads = cursor.fetchone()[0]

    cursor.execute(

        "SELECT COUNT(*) FROM uploads WHERE extraction_method='GPT-4o Vision'"

    )

    vision_docs = cursor.fetchone()[0]

    cursor.execute(

        "SELECT COUNT(*) FROM uploads WHERE extraction_method='PyPDF2'"

    )

    pdf_docs = cursor.fetchone()[0]

    conn.close()

    return {

        "total_uploaded_documents": total_uploads,

        "text_pdfs": pdf_docs,

        "vision_processed_documents": vision_docs

    }

# ==========================================================
# List All Quotations
# ==========================================================

@app.get("/quotations")

def get_all_quotations():

    conn = sqlite3.connect(DATABASE)

    conn.row_factory = sqlite3.Row

    cursor = conn.cursor()

    cursor.execute("""

    SELECT

    quotation_number,

    customer_name,

    subtotal,

    tax,

    grand_total,

    status,

    created_at

    FROM quotations

    ORDER BY created_at DESC

    """)

    rows = cursor.fetchall()

    conn.close()

    return [dict(row) for row in rows]

# ==========================================================
# Get Quotation
# ==========================================================

@app.get("/quotation/{quotation_number}")

def get_quotation(quotation_number:str):

    conn=sqlite3.connect(DATABASE)

    cursor=conn.cursor()

    cursor.execute("""

    SELECT quotation_json

    FROM quotations

    WHERE quotation_number=?

    """,(quotation_number,))

    row=cursor.fetchone()

    conn.close()

    if row is None:

        raise HTTPException(

            status_code=404,

            detail="Quotation not found"

        )

    return json.loads(row[0])

@app.get("/rejected-quotations")
def get_rejected_quotations():

    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row

    cursor = conn.cursor()

    cursor.execute("SELECT * FROM rejected_quotations")

    rows = [dict(r) for r in cursor.fetchall()]

    conn.close()

    return rows