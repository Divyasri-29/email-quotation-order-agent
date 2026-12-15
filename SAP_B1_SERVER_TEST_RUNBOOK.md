# SAP Business One Server Test Runbook

This runbook takes the Email Quotation Order Agent from a fresh clone to an end-to-end SAP Business One (SAP B1) and email test. It covers environment checks, dependency installation, SAP Service Layer connectivity, Microsoft Graph mail configuration, a sample RFQ, approval, and verification of the created SAP documents.

> **Important:** In `SAP_B1_MODE=service_layer`, submitting an RFQ creates a real SAP Sales Quotation. Approving it creates a real SAP Sales Order. Test in a non-production SAP company with a dedicated test customer and item. Only approve the quotation if you intend to create that order.

## What the end-to-end flow does

1. The agent checks the configured Microsoft 365 Inbox for unread messages about a quotation every 20 seconds.
2. It extracts the customer and requested products from the email body using OpenAI.
3. It reads the exact customer and matching item from SAP B1, checks active status, price-list price, and (for inventory items) stock.
4. It creates a SAP Sales Quotation and stores a local record and PDF.
5. It emails the quotation PDF to the sender.
6. When the customer replies with approval and the subject still contains the agent's `QT...` reference, the agent creates a SAP Sales Order based on the SAP Sales Quotation and emails the order PDF.

The app also supports a manual document-upload route. `POST /upload` creates a quotation but does **not** send it by email; use the monitored Inbox workflow below to test email sending.

## 1. Prepare the SAP test data

Before starting the app, ask the SAP administrator to identify or create:

- A **test Business Partner** with an exact `CardName`, active and not frozen.
- A **test item** with an exact `ItemName`, an active price in that customer's assigned price list, and stock available if it is an inventory item.
- A valid document currency configured for that company.
- An SAP B1 user permitted to read Business Partners and Items and add Sales Quotations and Sales Orders.
- The Service Layer base URL, company database name, user, and password. The usual URL shape is `https://<sap-server>:50000/b1s/v1`; use the URL and port supplied by the administrator.

Use the exact Business Partner `CardName` and Item `ItemName` in the RFQ. The customer lookup requires an exact name match. The item lookup accepts an exact item name or a single unambiguous partial match. Ambiguous/missing matches or a missing price are rejected. The price comes from the customer's SAP price list; SAP determines final document tax and totals.

## 2. Clone the repository and create an isolated Python environment

Run these commands on the remote server in the directory where you want the application:

```bash
git clone https://github.com/Divyasri-29/email-quotation-order-agent.git
cd email-quotation-order-agent

python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Use a currently supported Python 3 version installed by your server administrator. If `python3 -m venv` reports that the `venv` module is missing, install the operating-system package for Python virtual environments, then repeat the command.

## 3. Check environment configuration without displaying credentials

Create a private `.env` file if one does not already exist:

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

If your credentials are already present in `.env`, do **not** overwrite the file. Verify that it contains the variable names below. Do not paste credentials into chat, terminal screenshots, tickets, or source control.

Required for application startup and processing:

```env
OPENAI_API_KEY=<your OpenAI API key>
OPENAI_MODEL=gpt-4o
SAP_B1_MODE=service_layer
SAP_B1_BASE_URL=https://<your SAP server>:50000/b1s/v1
SAP_B1_COMPANY_DB=<your SAP company database>
SAP_B1_USERNAME=<SAP integration user>
SAP_B1_PASSWORD=<SAP integration password>
SAP_B1_VERIFY_SSL=true
SAP_B1_TIMEOUT_SECONDS=30
```

Required for the automatic email workflow:

```env
TENANT_ID=<Microsoft Entra tenant ID>
CLIENT_ID=<Entra application client ID>
CLIENT_SECRET=<Entra application client secret>
EMAIL_USER=<mailbox UPN or email address monitored by the agent>
```

The Entra application needs administrator-consented Microsoft Graph **application** permissions to read/update mail and send mail (commonly `Mail.ReadWrite` and `Mail.Send`). The agent uses client-credentials authentication and reads unread Inbox messages. Confirm the organization’s mailbox access policy permits the application to access `EMAIL_USER`.

The app defaults to mock mode if `SAP_B1_MODE` is missing. For a live SAP test, set it exactly to `service_layer`.

Use a dedicated test mailbox or ensure its unread Inbox contains only messages that are safe for this agent to process. The monitor polls unread Inbox messages, not just the RFQ you are currently testing.

Check that settings are present without printing their values:

```bash
python - <<'PY'
from dotenv import dotenv_values

config = dotenv_values(".env")
required = [
    "OPENAI_API_KEY",
    "SAP_B1_MODE",
    "SAP_B1_BASE_URL",
    "SAP_B1_COMPANY_DB",
    "SAP_B1_USERNAME",
    "SAP_B1_PASSWORD",
]
email = ["TENANT_ID", "CLIENT_ID", "CLIENT_SECRET", "EMAIL_USER"]

for name in required:
    value = config.get(name)
    print(f"{name}: {'SET' if value else 'MISSING'}")
for name in email:
    value = config.get(name)
    print(f"{name}: {'SET' if value else 'MISSING'}")

print("SAP_B1_MODE is service_layer:",
      config.get("SAP_B1_MODE", "").strip().lower() == "service_layer")
PY
```

For the full email test, every listed email setting must show `SET`. Keep `.env` out of Git; this repository ignores it.

## 4. Check network and SAP Service Layer login

The server must be able to resolve and reach the SAP Service Layer host and port. Ask the SAP/network administrator to allow the route through any firewall. Keep TLS verification enabled. If SAP uses an internal certificate authority, install that CA certificate into the server's trusted certificate store; do not disable certificate checks as a production workaround.

Run an authenticated login using the app's client. It prints only a success message and does not print the password or session cookie:

```bash
python - <<'PY'
from dotenv import load_dotenv
load_dotenv(".env")

from sap_b1_client import SAPB1Client

client = SAPB1Client()
try:
    client.login()
    print("SAP B1 Service Layer login succeeded.")
finally:
    client.close()
PY
```

If this fails, check the following before proceeding:

- The base URL is reachable from this server and ends in `/b1s/v1` (no additional `/Login` in the configured URL).
- The company database, username, and password are correct and the SAP user is not locked.
- The Service Layer is running and accessible from this host.
- TLS certificates are trusted by the server.
- Firewall rules permit the configured Service Layer port.

A successful login only proves authentication and network connectivity. The later RFQ test is what verifies master-data reads and document permissions.

## 5. Start the agent and check the API

For an initial server test, bind to loopback so the unauthenticated API is not exposed to the network:

```bash
source .venv/bin/activate
uvicorn main:app --host 127.0.0.1 --port 8000
```

Keep this terminal open during the test. On startup, the app starts its Inbox monitor; it polls approximately every 20 seconds. With valid Graph credentials, the log should show the monitor started and should not repeatedly report mailbox authentication errors.

In a second SSH session on the server:

```bash
curl -fsS http://127.0.0.1:8000/
```

Expected response includes `"status":"Running"`. To open Swagger UI from your own computer without exposing the API publicly, create an SSH tunnel:

```bash
ssh -L 8000:127.0.0.1:8000 <server-user>@<server-host>
```

Then open `http://127.0.0.1:8000/docs` locally. Do not expose this unauthenticated API to the public Internet; its endpoints can create SAP documents.

## 6. Check Microsoft Graph Inbox access

In Swagger UI, run `GET /fetch-emails` once. It should return a Microsoft Graph response containing a `value` array. The array may be empty if there are no unread messages. This endpoint can return email content, so inspect it only in a trusted session and do not post the response in public logs or tickets.

If it fails, check the Entra tenant/client/secret, admin consent for the required application permissions, mailbox access policy, and `EMAIL_USER`. Mail credentials are separate from SAP credentials.

## 7. Prepare a safe sample RFQ

Replace the bracketed fields below with the **exact test customer and item names from SAP B1**. Choose a test mailbox address you control as the sender. Send the message **to the mailbox configured as `EMAIL_USER`**. Keep the currency valid for the SAP company.

**Subject**

```text
RFQ - SAP B1 integration test
```

**Body**

```text
Hello Sales Team,

Please provide a quotation for the following requirement:

Customer: [EXACT SAP BUSINESS PARTNER CARDNAME]
Currency: [VALID SAP CURRENCY, for example USD if configured]

Requested items:
- [EXACT SAP ITEM ITEMNAME] | Quantity: 1

This is a non-production end-to-end integration test.
Please send the quotation to [YOUR TEST SENDER EMAIL ADDRESS].

Regards,
SAP B1 Integration Test
```

The Inbox monitor classifies the email body, extracts the customer and line item, validates them in SAP, and creates a Sales Quotation. It then sends a quotation email with a PDF attachment to the message sender. Allow up to 20–40 seconds for polling and processing; GPT and SAP response time may add delay.

The test RFQ can be sent as plain-text email; no PDF attachment is needed because the current email workflow processes the message body. If you also want a PDF upload test, save the sample body as a document, replace all bracketed fields, export it as a text-based PDF, and upload it in Swagger using `POST /upload`. This upload path tests PDF extraction, OpenAI, SAP validation, and SAP quotation creation, but it does not send an email.

## 8. Verify the SAP Sales Quotation and quotation email

Check all of the following:

1. The agent log reports a successful business request rather than a validation or SAP error.
2. The test sender receives an email with subject `Quotation QT...` and an attached quotation PDF.
3. In SAP B1, a Sales Quotation exists for the test Business Partner and requested item. The agent uses the generated `QT...` value as `NumAtCard`; SAP assigns its own document number (`DocNum`).
4. The local quotation API shows the quotation as awaiting approval:

   ```bash
   curl -fsS http://127.0.0.1:8000/quotations
   ```

   Record the exact `quotation_number` (`QT...`) from the result. The number in the email subject is the reference the reply handler needs.

The PDF is also saved under the application's `quotations/` directory on the server. It is generated from SAP's returned document totals.

The exact document numbers and amounts are assigned by SAP. A successful quotation email/PDF should contain information in this shape:

```text
Subject: Quotation QT<generated-reference>

Quotation Number: QT<generated-reference>
Customer: <SAP customer name>
Subtotal: <SAP subtotal> <currency>
Tax: <SAP tax> <currency>
Grand Total: <SAP total> <currency>

Attachment: QT<generated-reference>.pdf
```

Do not use the example placeholders as SAP document numbers, item codes, or prices.

## 9. Approve the quotation and verify the SAP Sales Order

Reply to the quotation email from the same test sender mailbox. Preserve the subject so it still contains the `QT...` reference, for example:

**Subject**

```text
Re: Quotation QTXXXXXXXX
```

Replace `QTXXXXXXXX` with the exact reference received. The reply body should be unambiguous:

```text
Approved. Please proceed with this quotation and create the Sales Order.
```

The Inbox monitor recognizes the quotation reference in the subject, classifies the reply as approved, creates a SAP Sales Order **based on the SAP Sales Quotation**, marks the email read, and emails a Sales Order PDF to the sender. Wait for the next polling interval and check the application log and inbox.

Verify:

1. SAP B1 now has a Sales Order linked to the Sales Quotation.
2. The test sender receives a Sales Order confirmation email and PDF.
3. The local API reports the created order:

   ```bash
   curl -fsS http://127.0.0.1:8000/sales-orders
   ```

The number in the confirmation is SAP's Sales Order document number. A successful flow should show the local quotation as `ORDER_CREATED`.

The order confirmation should have this general shape, with the actual document number assigned by SAP:

```text
Subject: Sales Order <SAP document number> Created

Sales Order Number: <SAP document number>
Quotation Number: QT<generated-reference>
Customer: <SAP customer name>
Total Amount: <SAP total> <currency>
Status: CREATED

Attachment: <SAP document number>.pdf
```

### Optional API-driven approval test

If testing the RFQ through `POST /upload` instead of email, copy the returned `quotation_number`. Then use Swagger or:

```bash
curl -fsS -X POST http://127.0.0.1:8000/approve/QTXXXXXXXX
curl -fsS -X POST http://127.0.0.1:8000/create-sales-order/QTXXXXXXXX
```

Replace the placeholder with the exact quotation reference. This tests the local approval API and SAP order creation, but not email delivery or email-reply processing. Do not run both the email approval and API approval for the same quote.

## 10. Useful verification and cleanup

Check quotation/order records through the API:

```bash
curl -fsS http://127.0.0.1:8000/quotations
curl -fsS http://127.0.0.1:8000/sales-orders
```

The SQLite database and generated PDFs are local application state. Preserve the application directory and back up the database if you need to keep the test history. Do not commit the `.env`, database, uploaded email/PDFs, or generated customer documents.

To stop the foreground test server, press `Ctrl+C` in its terminal. The test SAP documents remain in SAP; follow your organization's process to cancel or close them if appropriate.

## Troubleshooting

| Symptom | Check |
|---|---|
| Startup says `OPENAI_API_KEY not found` | `.env` is in the current repository directory, readable by the service user, and contains a valid key. |
| SAP config incomplete | `SAP_B1_MODE=service_layer` and the four SAP settings are present in `.env`. |
| SAP login times out or TLS fails | Server-to-SAP route/firewall, URL/port, Service Layer availability, and trusted TLS certificate. |
| SAP login returns unauthorized | Company database, username/password, account status, or SAP authentication policy. |
| Customer not found | The extracted customer text must match SAP `CardName` exactly. |
| Product not found/ambiguous | Use the exact SAP `ItemName`; confirm only one partial match is returned. |
| Price not found | Confirm the Business Partner price list contains a price for that item. |
| Insufficient stock | Choose an inventory test item with enough stock, or use a non-inventory service item configured in SAP. |
| SAP rejects currency, tax, or document | Use a valid configured currency; verify item tax setup, posting periods, BP status, and SAP user's add-document permissions. |
| No quotation email arrives | Check Graph app permissions/admin consent, `EMAIL_USER`, sender address, `Mail.Send`, Sent Items, and the app log. |
| Inbox errors repeat every 20 seconds | Check the Graph tenant/client/secret, mailbox access policy, Graph permissions, and outbound network access to Microsoft Graph. |
| Approval email is ignored | Reply to the original quotation email; preserve the `QT...` reference in the subject and use a clear approval phrase. |
| `/upload` created a quotation but no email arrived | This is expected: `/upload` does not send the quotation email. Use the Inbox RFQ workflow to test mail. |

When sharing a failure report, redact passwords, API keys, client secrets, cookies, email addresses, customer data, and complete request/response bodies.
