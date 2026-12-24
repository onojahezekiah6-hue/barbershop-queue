# Barbershop virtual queue

Run (Python 3.9+, no installs needed):

    python3 server.py

- Customers: http://localhost:8000/
- Barber: http://localhost:8000/barber  (default PIN 1234)

Configure with environment variables:
BARBER_PIN, BANK_NAME, ACCOUNT_NAME, ACCOUNT_NUMBER, WEBHOOK_SECRET, PORT, QUEUE_DB.
Edit the hairstyles/prices in the STYLES list at the top of server.py (before first run, or edit the `styles` table).

## Flow
1. Customer picks a style, gets bank details + a payment reference, transfers, taps "I've paid".
2. Barber taps "Payment received" (or a payment gateway calls POST /api/webhook/payment with
   {"reference": "..."} and an HMAC-SHA256 signature of the body in X-Signature). Customer gets a queue number.
3. Customer chooses when to be alerted (1, 3, 5 or custom people ahead). The page shows a banner + sound.
4. Barber taps Start / Finished. Finishing advances the queue automatically.
5. Customer sees a thank-you and picks when they'll need their next cut; the barber dashboard lists reminders coming due.

Missed turns: if the front customer isn't started within 10 minutes they're marked "missed" and can rejoin at the back.

## Before real use
Serve behind HTTPS, change the PIN and WEBHOOK_SECRET, and add SMS/WhatsApp sending if you need alerts when the page is closed.
