# 0038. Roles, permissions and role dashboards (PR 1 of the dashboard thread)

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
