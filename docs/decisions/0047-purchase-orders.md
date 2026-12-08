# 0047. Purchase orders

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-08: "we must include a preventive maintenance module for our equipment that is managed by the system along with an inventory of parts and orders." Decision 0043 covers preventive maintenance and decision 0046 the parts inventory. This decision covers the orders.

Canon trace, read on the canon folder 2026-12-08:

- D17 v94 §14, Financial Operations Procedures: "Spending above the General Manager's authority requires the Principal's approval before purchase is made, not after. Card limits, replenishment thresholds, and approval workflows are defined in each property's supplement." And: "All invoices route to the central accounting lead the same day received. The General Manager never holds an invoice."
- D02 v157 §16, Property Purchasing: "Every purchase requires a receipt. ... Spending authority, card limits, approval requirements, and purchasing procedures are governed by D17."
- D02 v157 §22, Decision Authority by Role: the maintenance technician spends up to $250; the General Manager up to $500, or up to $1,000 for emergencies, and escalates non-emergency spending above $500. These figures are held as standards since decision 0005 (authority.maintenance_technician, authority.general_manager, authority.on_call_emergency).

Cohort trace: register v04 F05.11 (purchasing and inventory); PM matrix MNT06 (9 of 14), adjacent PRO01, PRO03 and PRO05. The coverage audit of 2026-12-08 marks F05.11 not built.

## Decision

1. **Orders** (`supply.purchase_order`, `supply.po_line`) go to a vendor that serves the property, numbered per property (PO-KBX-0001), optionally for a service request, optionally marked an emergency. A line is a part into a stockroom or a described item. Lines are frozen once the order is submitted.
2. **Approval** is set when the order is submitted, from its total and the standards in force: at or under the technician's figure it is approved at once; at or under the General Manager's figure (the emergency figure for an emergency order) the General Manager approves; above that the Principal approves, before the order is placed. Each decision is kept (`supply.po_approval`). A decline needs a reason.
3. **Placing** marks the approved order sent to the vendor. Nothing unapproved can be placed or received.
4. **Receiving** (`supply.receipt`, `supply.receipt_line`) records what arrived and the packing slip. Stocked lines enter their stockroom as receipt movements at the order's cost; described lines are expensed to Repairs and maintenance. One posting credits Received not invoiced. No line receives more than was ordered.
5. **The three-way match** (`supply.vendor_invoice`) is the receipt of the vendor's invoice: it is set against what was received and not yet invoiced, and nothing posts. A difference waits until a manager accepts it with a reason. The invoice then follows the owner's payables sequence (2026-12-08): "receipt of invoice > approval of invoice > entry of invoice > request for payment > approval of payment > payment issued > invoice marked paid". Accounts payable holds every step after receipt; its entry step calls `orders.enter_invoice`, which posts Dr Received not invoiced, Cr Vendor payables, with any accepted difference to Inventory adjustments, once. Every invoice is recorded as with accounting the moment it is entered. An order fully received and fully invoiced closes on the purchasing side.
6. **Screens**: /team/maintenance/orders (what waits on the caller, committed spend, received but not invoiced, a new order with up to six lines) and each order's page (lines, approval and its basis, receive, invoices, cancel, the vendor with Call, Text and Email). Each vendor on the Parts reorder list has "Start an order", which drafts its lines at last cost.
7. **Access**: the Purchase Orders feature (F05.11) joins the role catalog with its route guard; the technician may view and add.

## Rulings held for the owner's veto

- The approval figures are the per-incident figures the canon sets in D02 §22, read from the standards; a property supplement may later set its own.
- The Principal's role holds the Principal's approval; the property, district and asset manager roles hold the General Manager's.
- No one approves an order they requested.
- An invoice matches when it equals the value received to the cent; any difference waits for a manager.
- An accepted difference posts to Inventory adjustments.

## Named gaps

- **Accounts payable** is built in its own decision (vendor payments). Until it is on main, matched invoices wait at receipt with their value still in Received not invoiced. Once it is, each invoice becomes a bill at receipt (`payables.bill.po_invoice_id`), carrying its match as evidence for the approval, and the entry step posts it through `orders.enter_invoice`.
- **Sending the order** to the vendor by email from the platform waits on the email provider keys (decision 0032); for now the order is marked ordered by hand.
- **Property supplement figures**: D17 §14 leaves card limits and approval workflows to each supplement; the platform uses the D02 §22 figures until a supplement's are entered.
