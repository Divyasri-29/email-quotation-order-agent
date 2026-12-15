# 📧 Email → Quotation → Order AI Agent

## Overview

The **Email → Quotation → Order AI Agent** is an AI-powered automation solution built using **FastAPI**, **OpenAI GPT-4o**, and **SQLite**. The agent automates the complete Quote-to-Order process by understanding business documents such as PDFs, DOCX files, email files, and images.

Instead of manually reading customer requests and creating quotations, the AI extracts the required information, validates it against SAP Business One master data, generates quotations, manages approvals, and finally creates Sales Orders.

The application defaults to local SAP mock data (`sap_mock_data.json`) for development. It can also connect to SAP Business One through the Service Layer to validate customers and items, create Sales Quotations, and convert approved quotations into Sales Orders.

---

# Project Workflow

```
Customer Uploads Document
            │
            ▼
Document Upload (PDF / DOCX / EML / Image)
            │
            ▼
Text Extraction
(PyPDF2 / GPT-4o Vision)
            │
            ▼
AI Document Understanding
            │
            ▼
Structured Business Data
            │
            ▼
SAP B1 Validation
(Mock data or Service Layer)
            │
            ▼
Quotation Generation
            │
            ▼
Quotation Approval
            │
            ▼
Sales Order Creation
```

---

# Features

## Document Upload

Supports uploading the following file formats:

- PDF
- DOCX
- EML (Email)
- PNG
- JPG
- JPEG

---

## Intelligent Text Extraction

The application automatically selects the best extraction method.

### Text-based PDF

Uses **PyPDF2**

### Scanned PDF / Image PDF

Uses **GPT-4o Vision**

### Images

Uses **GPT-4o Vision**

### DOCX

Uses **python-docx**

### Email (.eml)

Uses Python Email Parser

---

## AI Document Understanding

After extracting text, GPT-4o understands the business document and converts it into structured JSON.

Example:

```json
{
    "document_type": "Quotation",
    "customer_name": "Customer Name",
    "quote_number": "0000226",
    "currency": "USD",
    "items": [
        {
            "description": "HVAC system inspection",
            "quantity": "1"
        }
    ]
}
```

---

## SAP Validation

In mock mode, the application validates against `sap_mock_data.json`.

Validation includes:

- Customer Validation
- Product Validation
- Stock Validation
- Pricing Validation

Example:

```json
{
    "customer_validation": "PASS",
    "product_validation": "PASS",
    "overall_status": "APPROVED"
}
```

In Service Layer mode, customer status, item availability, and customer price-list prices are read from SAP Business One. The application creates an SAP Sales Quotation when a request passes validation. Once approved, it creates the SAP Sales Order from that quotation. SAP document numbers and SAP-calculated totals are retained with the local records.

---

## Quotation Generation

If validation succeeds, the application automatically generates a quotation.

Features:

- Generates Quotation Number
- Calculates Subtotal
- Calculates Tax
- Calculates Grand Total
- Saves quotation into database

Example:

```json
{
    "quotation_number":"QT7A92BCDF",
    "status":"PENDING APPROVAL"
}
```

---

## Quotation Approval

Manager can approve or reject quotations.

Possible statuses:

- Pending Approval
- Approved
- Rejected

---

## Sales Order Creation

Only approved quotations can be converted into Sales Orders.

Sales Order Example

```json
{
    "sales_order_number":"SO91AB1234",
    "status":"CREATED"
}
```

---

# Technologies Used

| Technology | Purpose |
|------------|---------|
| Python | Backend |
| FastAPI | REST API |
| OpenAI GPT-4o | AI Document Understanding |
| GPT-4o Vision | OCR for Images & Scanned PDFs |
| SQLite | Local Database |
| PyPDF2 | PDF Text Extraction |
| PyMuPDF (fitz) | PDF Image Rendering |
| python-docx | DOCX Reading |
| Pillow | Image Processing |
| dotenv | Environment Variables |

---

# Project Structure

```
EmailQuotationOrderAgent/

│

├── main.py

├── uploads/

├── quotation_history.db

├── sap_mock_data.json

├── .env

├── requirements.txt

└── README.md
```

---

# API Endpoints

## Home

```
GET /
```

Returns application status.

---

## Upload Document

```
POST /upload
```

Uploads document and performs:

- Text Extraction
- AI Understanding
- SAP Validation
- Quotation Generation

---

## Dashboard

```
GET /dashboard
```

Shows upload statistics.

---

## Get Uploaded Document

```
GET /upload/{upload_id}
```

Returns

- Extracted Text
- Structured JSON

---

## List Quotations

```
GET /quotations
```

Returns all quotations.

---

## Get Single Quotation

```
GET /quotation/{quotation_number}
```

Returns quotation details.

---

## Approve Quotation

```
POST /approve/{quotation_number}
```

Updates quotation status.

---

## Reject Quotation

```
POST /reject/{quotation_number}
```

Rejects quotation.

---

## Create Sales Order

```
POST /create-sales-order/{quotation_number}
```

Creates Sales Order after approval.

---

## Get Sales Orders

```
GET /sales-orders
```

Returns all Sales Orders.

---

# Database

The application uses SQLite.

Tables

### uploads

Stores

- Uploaded File
- Extracted Text
- Structured JSON

---

### quotations

Stores

- Quotation Number
- Customer
- Amount
- Status
- Quotation JSON

---

### sales_orders

Stores

- Sales Order Number
- Quotation Reference
- Customer
- Sales Order JSON

---

# AI Workflow

```
Upload Document

↓

Extract Text

↓

Understand Business Document

↓

Convert to Structured JSON

↓

Validate SAP Data

↓

Generate Quotation

↓

Manager Approval

↓

Generate Sales Order
```

---

# Current Implementation

Implemented

- Upload PDF
- Upload DOCX
- Upload EML
- Upload Images
- GPT-4o Vision OCR
- AI Business Document Understanding
- SAP Mock and Service Layer Integration
- Automatic Quotation Generation
- Quotation Approval
- Sales Order Creation
- SQLite Storage
- Swagger API Testing

---

# Future Enhancements

Possible SAP extensions:

- Broader SAP B1 master-data and document synchronization

Possible Future Features

- SAP BTP Integration
- SAP Joule Integration
- Email Notification
- Approval Workflow
- Role-Based Authentication
- Audit Logs
- PDF Quotation Generation
- AI Chat Assistant
- SAP Build Process Automation Integration

---

# How to Run

## SAP Business One Service Layer (Optional)

The app remains in mock mode unless `SAP_B1_MODE=service_layer` is explicitly set. Add these settings to `.env` to enable SAP B1:

```env
SAP_B1_MODE=service_layer
SAP_B1_BASE_URL=https://<sap-server>:50000/b1s/v1
SAP_B1_COMPANY_DB=<company-database>
SAP_B1_USERNAME=<sap-user>
SAP_B1_PASSWORD=<sap-password>
SAP_B1_VERIFY_SSL=true
SAP_B1_TIMEOUT_SECONDS=30
```

Keep credentials in `.env` or a secrets manager and do not commit them. TLS certificate verification is enabled by default; configure a trusted certificate on the Service Layer rather than disabling verification in production.

To keep using the local mock data, set `SAP_B1_MODE=mock` or leave the setting unset. Live SAP requests fail explicitly if credentials are incomplete or the Service Layer returns an error; they do not fall back to mock data.

For quick remote-server install/run commands and a sample SAP/email end-to-end test, see [SAP_B1_SERVER_TEST_RUNBOOK.md](./SAP_B1_SERVER_TEST_RUNBOOK.md).

## Step 1

Clone the repository

```bash
git clone <repository-url>
```

---

## Step 2

Install dependencies

```bash
pip install -r requirements.txt
```

---

## Step 3

Create a `.env` file

```
OPENAI_API_KEY=your_openai_api_key
OPENAI_MODEL=gpt-4o
SAP_B1_MODE=mock
```

---

## Step 4

Run the application

```bash
uvicorn main:app --reload
```

---

## Step 5

Open Swagger UI

```
http://127.0.0.1:8000/docs
```

---

# Testing Flow

1. Upload a business document.
2. AI extracts text.
3. GPT-4o understands the document.
4. SAP mock validation is performed.
5. Quotation is generated.
6. Approve the quotation.
7. Create the Sales Order.
8. View Sales Orders.

---

# Business Benefits

- Reduces manual quotation preparation.
- Automates document understanding.
- Improves processing speed.
- Reduces human errors.
- Supports SAP B1 Quote-to-Order through the Service Layer.
- Easy migration to real SAP APIs.
- Modular architecture for enterprise deployment.

---

# Author

**R Divya Sri**

Custom AI Agent Project

Email → Quotation → Order Automation using FastAPI, OpenAI GPT-4o, and SAP Mock Integration.