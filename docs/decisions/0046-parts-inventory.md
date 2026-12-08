# 0046. Parts inventory

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-08: "we must include a preventive maintenance module for our equipment that is managed by the system along with an inventory of parts and orders." Decision 0043 covers preventive maintenance. This decision covers the parts the maintenance team keeps and what they cost. Purchase orders follow in their own decision.

Canon trace, read on the canon folder 2026-12-08:

- D02 v157 §04, The Maintenance Shop: "Parts are organized for access, not piled for convenience."
- D02 v157 §16, Property Purchasing: every purchase carries its receipt; D17 v94 governs purchasing authority.
- D17 v94 S-04, Physical Plant: each system's preferred vendor; D07 v68: a vendor's record of materials used feeds the maintenance record.

Cohort trace: register v04 F05.11 (purchasing and inventory): PM matrix MNT06, parts and inventory tracking, offered by 9 of 14 property management systems; adjacent PRO01, PRO03 and PRO05. The cohort coverage audit of 2026-12-08 marks F05.11 not built.

## Decision

1. **Stockrooms** (`supply.stockroom`): a shop, warehouse, truck or closet at a property.
2. **The catalog** (`supply.part`): the property's parts by SKU (unique per property, case ignored), with unit, category, maker and part number, the vendor it is bought from (from the vendor register) and the kind of equipment it fits.
3. **Bins** (`supply.bin`): where a part sits in a stockroom, with its minimum, reorder point and maximum; the database holds minimum ≤ reorder point ≤ maximum.
4. **Movements** (`supply.movement`) are the only way stock changes, append-only: the opening count, receipts (with purchase orders), issues to a service request, returns from one, count adjustments with a reason, and transfers in pairs. Each carries quantity, unit cost and value. Stock on hand never goes below zero: the database refuses it, one writer per stock line at a time.
5. **The books follow the stockroom** in the same database transaction, through the ledger's unit of work, under the subledger `inventory`:
   - the opening count: Dr Parts and supplies inventory, Cr Owner equity;
   - parts to a request: Dr Repairs and maintenance, Cr Parts and supplies inventory, at average cost;
   - parts returned unused: the reverse, at the cost they left at;
   - a recount: the difference against Inventory adjustments;
   - a move between stockrooms: nothing posts.
   The parts inventory account equals the value of stock on hand.
6. **Costed to the equipment**: a part issued to a request that names a piece of equipment carries that piece, so the equipment page shows parts to date and each request's parts cost.
7. **Screens**: /team/maintenance/parts (stock on hand with its state, the reorder list by vendor with Call, Text and Email, recent movements, and the forms to add a part with its first count, record a count, move parts, set bin levels and add a stockroom); a Parts card on each request (use parts from stock, return unused); and step 4 on the field phone, "Parts used", which draws from stock, offering the parts that fit the request's equipment first, and still takes a note for a part bought on the way.

## Rulings held for the owner's veto

- Weighted average cost per stockroom and part.
- The opening count is credited to owner equity: stock bought before the platform was expensed in books the platform does not hold.
- A part issued to a request that names a piece of equipment is costed to that piece.
- A reorder suggestion fills the bin back to its maximum.
- A stock line below its minimum is short; at or below its reorder point it is to reorder.

## Named gaps

- **Receiving and purchase orders** arrive with the next decision. Until then, parts bought are recorded with a count.
- **Accounts payable** is not built. Receipts will credit an accrual until it is.
- **Dashboards**: low-stock and parts-cost widgets follow the role model (PR 42).
