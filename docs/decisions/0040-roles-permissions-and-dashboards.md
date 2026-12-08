# 0040. Roles, permissions and role dashboards (PR 1 of the dashboard thread)

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-08 the owner called role dashboards critical. Every user experience needs its own dashboard, built dynamically as roles are defined. The owner named these roles: owner, district manager, property manager, asset manager, resident, guest, maintenance tech, maintenance supervisor, accountant, controller, bookkeeper, "and others". The owner then added: "full Enable, View, Add, Edit, Delete functionality for each feature and function in the system. organize it efficiently around roles and role definitions." On the decision card the owner chose to treat "owner" as two roles: the principal inside the console, and an outside owner of record on the owner door.

Trace: register v04 F01.05 (identity, roles and access; PM cohort INT04, 11 of 14; canon source on that row D16 §09, D02 §18, D11), F03.10 (team member workspace; cohort gap, PM Gaps to Own rank 6), F08.01 (asset performance dashboards; PM AIM04, 13 of 14), and the door functions F03.04, F03.05, F03.07, F03.08 and F03.09. The canon sources are as recorded on those register rows; the canon text was not reread for this decision.

Mockups for review (synthetic data, assembled by this code): `/mnt/project-files/design/dashboards/*_2026-12-08_v02.png`.

## Decision

1. **One feature catalog** (`upp.access.catalog`, 91 features in 14 team modules and five outside doors). Each feature names the register functions it serves, its status on main (live, partial or planned), and which of View, Add, Edit and Delete mean something for it. Migration 0035 writes it to `access.feature`. A later feature is added in code and synced by a migration.
2. **Five rights per role per feature** (`access.grant`): Enable, View, Add, Edit, Delete. Add, Edit and Delete need View. A grant carries only the rights its feature offers, and only on the role's own door (trigger `access.grant_fits`).
3. **Roles are data** (`access.role`): name, door, scope (portfolio, district, property or own), summary and focus modules. Eighteen starting roles are seeded from `upp.access.roles`, and a seeded role an administrator has changed is never overwritten. Nothing in the code checks a role's name.
4. **Assignments** (`access.assignment`): a person holds a role at an entity for a period, ended by closing the range. `access.my_rights()` is the union of every role the person holds in force, counting only enabled grants on roles that are not retired. `access.can(feature, right)` answers one question.
5. **Who may change roles.** Role definitions can be read by anyone signed in, because they are not personal data. Defining or editing a role takes Roles And Permissions (Add or Edit), and retiring one takes Delete. Assigning people takes Team Members And Access, at the entities the administrator's team role reaches. Every change goes to the audit trail.
6. **Dashboards assemble themselves** (`upp.access.widgets`, 104 widgets). Each widget needs one feature and one right: View for a summary, Add or Edit for a work queue. Each widget also lists the scopes it fits. A person's dashboard shows their own pinned widgets first, then the role's focus modules, then everything else in rank order. The first eight figures form the strip, nine cards fill the grid, and the rest sit under More Widgets. A widget whose feature is planned or partial appears as a frame naming the register function it waits on. A card's action button (New Request, Enter Bill, Pay) appears only if the role holds that right.
7. **Call, Text and Email on every contact** (the owner's mockup comment, 2026-12-08). Every person named on a dashboard card carries the three buttons, and each outside door has a contacts card.

## Rulings held for the owner's veto

- Delete never erases. It means the record's own retire, withdraw, cancel, close or reverse, and the catalog says which for each feature.
- Switching Enable off hides a feature for the role and keeps its other rights, so it can be turned back on as it was.
- Scope has four levels: portfolio, district (a group of properties), property, and own records. Outside doors are always own.
- Roles name focus modules that lead their dashboard (a controller opens on Accounting).
- Row-level security on records is unchanged: team scope still comes from `governance.team_entities()`. Role rights decide screens, the rail and actions. Folding rights into row-level security is a later step.
- The demo assigns Jordan as property manager, Avery as asset manager and each resident the resident role.

## Next

PR 2: the role editor (`/team/admin/roles`) and the roles matrix. The dashboard route is assembled from `rights_of`, and the rail and routes follow the rights.

## PR 2: the role editor; the rail and routes follow the rights

- **Roles And Permissions** (`/team/admin/roles`, `upp.web.team_access`) shows the roles matrix: each role's rights by module, the people holding it, and the size of its dashboard. It also has the New Role form, which can start empty or copy another role. The role editor (`/team/admin/roles/{key}`) sets Enable, View, Add, Edit and Delete for every feature on the role's door. It also sets the role's name, scope and summary, and which modules lead its dashboard. A Dashboard Preview shows what the saved role will see. Retiring a role takes Delete and a reason. Every save runs under the administrator's own session.
- **The rail follows the rights.** Each rail entry appears only if the person's roles hold View on its feature, and a section with nothing in it is hidden. Administration appears only for Roles And Permissions.
- **Routes follow the rights** (`upp.access.catalog.GUARDS`, checked in the team door). A GET needs View. A POST that retires, removes or withdraws needs Delete, and any other POST needs Add or Edit. A refused request gets a 403 that says to ask the administrator. Today, search, the scope selector, documents and photos are open to every team member, and row-level security still decides which records they see.
- Property Manager gains View on Owners Of Record and Add on Card Payments (importing the processor's deposit file at the property). Merchant onboarding and risk rules stay with the controller.

Ruling held for the owner's veto: a team member with no role assigned yet holds the Property Manager role's rights, as currently set in the editor, until an administrator assigns one. Everyone who signed in before roles existed keeps working.

Features built by other threads since PR 1 joined the catalog here: Resident And Guest
Surveys (`insight.surveys`, decision 0039; Delete closes a survey; granted in full to the
property manager) and the Front Desk (`service.frontdesk`, decision 0041; Delete closes a
package or withdraws a guest pass; granted in full to the property manager through
`service.*` and to the community ambassador). Each has its rail entry and route guard.

## PR 3: the live dashboard

`/team/dashboard` ("Dashboard" first in the rail, page title My Dashboard) assembles each person's dashboard from
the rights their roles hold, by the same rule as the role editor's preview. It is drawn at the
role's own scope on the portfolio view, at the property scope once a property is chosen, and
always at `own` for a role scoped to its own work.

A widget shows real figures when `upp.web.team_dashboard` has a provider for it: occupancy,
vacant units, NOI, open balance, service open, past the clock, on time, deposits, cash and
leases to sign in the strip; watch list, properties, occupancy by class, service queue, past
the clock, open balance aging, promises, leases waiting, eviction matters, broadcasts, recovery
and roles as cards. Every figure is computed under the caller's row-level security from the
same queries the portfolio and today screens use, so a figure on the dashboard is the figure
its screen opens to. A live feature without a provider yet links to its screen; a planned
feature is a frame naming the register functions it waits on. A card's action button shows
only where its screen exists. Every contact carries Call, Text and Email, with a channel not on
file shown switched off.

Ruling held for veto: Today stays the landing page for now; My Dashboard becomes the landing
page once the remaining providers are wired.
