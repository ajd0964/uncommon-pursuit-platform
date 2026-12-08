# 0029. The property's real site map

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner commented on the asset detail mockup's grid of home sites: "should be the actual properties site map." Until now the asset record showed the sites in number order, and the surveyed plat was held until one was on file (decision 0012). Kingsbrook's plat is not in the project files or the repository, and it has been asked of the owner.

Cohort trace: ManageAmerica and Yardi Breeze MH show an interactive community map with site status, and the Hilton property map covers the hospitality side (decision 0014 cohort table). This decision closes that gap in the cohort.

## Decision

1. **The plan is an image** (migration 0027, `inventory.site_plan`).
   - A property's plat or site plan is filed as a PNG or JPEG, up to 20 MB and between 200 and 20,000 pixels each way.
   - Its size is read from the file's own header.
   - One plan is current. A new plan supersedes the old one, which is kept and never deleted.
2. **Each site is placed once** (`inventory.space_position`).
   - A placement is a point given as fractions of the plan's width and height.
   - Moving a site adds a new placement and keeps the earlier one.
   - When a new plan is filed, sites already placed carry over to the same place unless the team chooses to place them again.
3. **The asset record** shows the plan in its Home Sites card, with every placed site pinned and coloured:
   - plum: occupied and current;
   - gold: occupied and owes;
   - open ring: open.

   Without a plan the card keeps the number-order grid and links to filing the plat.
4. **The site map page** (/team/sitemap):
   - shows the plan full width with site numbers and a filter by status;
   - lets the team place or move a site by choosing it and tapping the plan, or by typing the two fractions when there is no script;
   - files or replaces the plan.

   Every pin opens its home site.
5. **The demonstration** files an invented plan of six streets off a spine road, with all 233 sites placed in number order. Kingsbrook's recorded plat replaces it when it arrives.
6. **Phone tab bar.** Today leads the tab bar on a phone. This follows from the rail order of decision 0028.

## Rulings held for the owner's veto

- PDF plats are saved as an image before filing. The browser cannot draw a PDF inside the map, and an uploaded SVG could carry script.
- The map shows status only (current, owes, open). Other layers (inspections, violations, service) come with PRs F and J.
- Pins are sized at one seventy-second of the plan's width, so the numbers are never cramped. On a phone the plan scrolls sideways instead of shrinking below 640 pixels.
