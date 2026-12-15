# Quick Test: Email Agent with SAP Business One

Use this short checklist on the remote server where the code and `.env` are already set up.

> **Use a SAP test company/customer/item.** The first email creates a real SAP Sales Quotation. Replying `Approved` creates a real SAP Sales Order.

## 1. Install dependencies and run the agent

From the project directory:

```bash
cd /path/to/email-quotation-order-agent
```

If this server does not already have a virtual environment:

```bash
python3 -m venv .venv
```

Activate it, install requirements, and start the agent:

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000
```

Run the app from the project directory so it loads the existing `.env`. Leave this terminal running; the Inbox monitor checks for unread email about every 20 seconds.

In another server terminal, confirm the API is running:

```bash
curl http://127.0.0.1:8000/
```

The response should include `"status":"Running"`. Do not display or send anyone the contents of `.env`.

## 2. Send a test quotation request

From a test mailbox, send an email **to the mailbox configured in `EMAIL_USER`**. Replace the two bracketed SAP values with the exact Business Partner `CardName` and item `ItemName` in SAP. Use a valid SAP company currency.

**Subject**

```text
RFQ - SAP B1 test
```

**Email body**

```text
Hello,

Please send me a quotation for:

Customer: [EXACT SAP BUSINESS PARTNER CARDNAME]
Currency: [VALID SAP CURRENCY]

Items:
- [EXACT SAP ITEM ITEMNAME] | Quantity: 1

This is a test request.

Regards,
[TEST SENDER NAME]
```

Wait up to a minute. The agent should validate the customer and item in SAP, create a SAP Sales Quotation, and email a quotation PDF back to the sender.

## 3. Approve the quotation and test order creation

Reply to the quotation email from the same test mailbox. Keep the `QT...` reference in the subject.

**Reply body**

```text
Approved. Please proceed with this quotation and create the Sales Order.
```

The agent should create a SAP Sales Order based on the quotation and send a Sales Order PDF to the sender. Check SAP B1 for both documents and their link.

## 4. Check the agent's records

On the server, these endpoints show the locally recorded quotations and orders:

```bash
curl http://127.0.0.1:8000/quotations
curl http://127.0.0.1:8000/sales-orders
```

After approval, the quotation should show `ORDER_CREATED`, and the order list should contain the SAP Sales Order number.

If the test does not work, check the running agent's terminal for the error. Common causes are a customer name or item name that does not exactly match SAP, no price in the customer's SAP price list, a currency not configured in SAP, or missing SAP/Graph permissions.

**Note:** `POST /upload` creates a quotation but does not email it. Use the Inbox email steps above to test quotation emails and approval replies.
