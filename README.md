# PubPilot --- Pub Management System

> **Project status:** Active development\
> **Current checkpoint:** Stages 8 to 14 complete (services). Stage 15
> screens and the later screen stages are built and tested: sales and
> cashier (15a to 15f), expenses and cash movements (16), daily closing
> (17), catalogue (18a), suppliers, deliveries and stock page (18b),
> stock counts, incidents, corrections and losses (19). 731 tests pass.
> Next: offline queue for the sales screen, then security, backups and
> deployment\
> **Business:** Cave Des Honorables · Cameroon\
> **Language:** French · **Currency:** XAF (FCFA) · **Timezone:**
> Africa/Douala

PubPilot is a pub-management application being developed to support
sales, billing, stock, expenses, daily reconciliation and owner
oversight for Cave Des Honorables.

This README is the working technical reference. It records confirmed
product decisions, the known implementation state, the agreed permission
policy, a proposed roadmap, engineering rules and current next actions.
Update it whenever a stage is completed or a business decision changes.

------------------------------------------------------------------------

## 1. Project goals

The application is intended to support:

-   Fast counter sales, mainly for walk-in customers.
-   Open bills / running tabs associated with a table or customer.
-   Cash, MTN Mobile Money and Orange Money payments, including split
    payments.
-   Receipts that can be printed or shared.
-   Product catalogue management, photos, categories, selling and
    purchasing units.
-   Deliveries, stock counts, stock incidents and controlled stock
    adjustments.
-   Expenses and cash movement tracking.
-   Customer credit, limits, due dates and repayments.
-   Daily closing with expected-versus-counted reconciliation.
-   An owner dashboard usable from a phone.
-   Owner, manager and employee accounts with role-based permissions.
-   Reliable operation with intermittent internet and safe
    synchronization when connectivity returns.

Prioritize the actual operating needs of this Cameroonian bar/drinking
spot over generic POS features that the business does not need.

## 2. Confirmed business and product decisions

  -----------------------------------------------------------------------
  Area                                Decision
  ----------------------------------- -----------------------------------
  Business                            Cave Des Honorables

  Country                             Cameroon

  Currency                            XAF / FCFA

  Timezone                            Africa/Douala

  Interface language                  French only

  Devices                             Android tablets and smartphones;
                                      mixed device use

  Hosting                             Cloud

  Connectivity                        Internet may be unreliable

  Frontend                            Django templates and JavaScript; no
                                      separate React/npm frontend
                                      currently planned

  Customer flow                       Mostly walk-in

  Billing                             Items, table or customer name,
                                      payment method and receipt

  Payment methods                     Cash, MTN MoMo and Orange Money

  Open bills                          Running tables/tabs

  Catalogue                           Product photos, categories, selling
                                      price, purchase cost, units and
                                      conversion factors

  Stock                               Deliveries, physical counts, open
                                      bottles and controlled adjustments

  Roles                               Owner, manager and employee

  Daily closing                       Manager submits; owner reviews and
                                      approves

  Product entry                       Manager may register a newly
                                      received product; it can be sold
                                      once entered

  Stock incidents                     Employees report; manager prepares
                                      an official adjustment request;
                                      owner approves

  Credit                              Owner authorizes customers and sets
                                      limits; manager can issue credit
                                      within the rules
  -----------------------------------------------------------------------

### Operating rules

-   A newly registered product does not require a separate owner
    approval before sale. Sensitive activity should still be visible to
    the owner through notifications when that workflow is implemented.
-   Managers can handle routine operations independently. Sensitive
    actions require the appropriate owner approval.
-   Reporting a stock incident must not itself change stock.
-   Stock adjustments affect stock only after approval.
-   Draft or returned stock adjustments may be cancelled by an owner or
    manager with a mandatory reason and an audit trail. Submitted or
    approved adjustments cannot be cancelled through that workflow.
-   Daily closing is submitted by the manager and approved by the owner.
-   Credit must be blocked when a customer's limit would be exceeded or
    the customer has overdue debt, according to configured rules.
-   Customer identification supports both name and phone number.
    Normalize Cameroon phone numbers consistently (including +237) and
    detect possible duplicates; do not silently merge customers.
-   A credit sale records revenue and a receivable. A later repayment
    records money received and must not create revenue a second time.
-   Financial records and stock movements should not be silently
    deleted. Corrections should use reversals or auditable adjustments.

## 3. Technology and local environment

### Current stack

-   Python 3.14.5
-   Django
-   Django REST Framework
-   PostgreSQL 18.3
-   psycopg
-   python-dotenv
-   Pillow
-   django-cors-headers
-   Django templates and JavaScript

### Recorded local setup

-   Windows and PyCharm.
-   Project directory: `C:\Users\user\PycharmProjects\pubpilot`
-   Virtual environment: `.venv`
-   Django project package: `config`
-   PostgreSQL database: `pubpilot_db`
-   Local PostgreSQL port: `5432`

Never put database passwords, API secrets, private keys, production
credentials or real customer information in this README or source
control. Keep secrets in environment variables, normally loaded from
`.env`. Maintain an `.env.example` with placeholder values only.

### Apps currently in the project

-   `accounts`
-   `core`
-   `catalog`
-   `inventory`
-   `customers`
-   `sales`
-   `finance` (expenses, cash movements, daily closing)
-   `dashboard` (role-scoped figures, services only)
-   `web` (all the screens)

Django's built-in applications are also installed.

### Sales and payment rules (confirmed December 2026)

-   Bills may stay open as running tabs. Any active member can open a
    bill, add items, remove items before payment, record payments and
    close it. The system records who did each.
-   Employees always sell at the catalogue price. There is no per-sale
    price override; the catalogue is the only source of prices.
-   A completed sale can be voided only by an owner or manager, with a
    mandatory reason. Voids are visible in the audit trail.
-   Payment methods: Cash, MTN MoMo and Orange Money. Mobile money
    requires the transaction reference, which can be used only once per
    network.
-   A bill can take several payments. Cash records the amount received
    and the change given.
-   A bill must be paid in full before it can be closed. "Close with
    debt" arrives in Stage 11 for named customers only.
-   Refunds are by the same method as the original payment, with a
    reason and the manager's name. Voiding a paid sale refunds every
    payment automatically.
-   Every paid bill gets a unique sequential receipt number that is
    never reused. A plain-text French receipt suitable for WhatsApp
    exists; printable/PDF receipts come with the screens (Stage 15).
-   Items cannot be added or removed once money has been taken on an
    open bill; a manager refunds the payment first. *(Rule proposed by
    the developer; confirm with the owner.)*

### Customer and credit rules (confirmed December 2026)

-   Credit is only for named customers the owner has approved, each with
    a name and a Cameroon phone number. Nobody unknown can leave with an
    unpaid bill.
-   Any active member may register a customer; they start pending with
    no credit. Only the owner approves a customer, sets or changes the
    credit limit and due period (14 days by default), and blocks or
    unblocks a customer.
-   Only a manager or owner can sell on credit; an employee cannot.
-   A credit sale is refused if the customer is not approved, has any
    overdue debt, or the new credit plus what they already owe would
    exceed their limit. A bill that is part paid puts only the unpaid
    part on credit.
-   Any active member can record a repayment (cash, MTN MoMo or Orange
    Money, same rules as payments including the one-use mobile-money
    reference). A repayment is not a new sale and creates no revenue.
    It pays the oldest unpaid credit bill first.
-   Only the owner can write off a debt, with a mandatory reason, and
    it is audited.
-   A credit sale can be voided by a manager or owner with a reason; its
    debt is cancelled and any repayments already made against it are
    refunded by their original method.

## 4. Repository structure

This is the known high-level structure, not a guarantee that every file
shown exists:

``` text
pubpilot/
├── .venv/
├── accounts/
│   ├── migrations/
│   └── ...
├── catalog/
│   ├── migrations/
│   └── ...
├── config/
│   ├── settings.py
│   ├── urls.py
│   └── ...
├── core/
│   ├── migrations/
│   └── ...
├── inventory/
│   ├── migrations/
│   ├── models.py
│   ├── services.py
│   ├── tests.py
│   └── ...
├── customers/
│   ├── migrations/
│   ├── models.py
│   ├── services.py
│   ├── tests.py
│   └── ...
├── sales/
│   ├── migrations/
│   ├── models.py
│   ├── services.py
│   ├── payment_services.py
│   ├── credit_math.py
│   ├── credit_services.py
│   ├── tests.py
│   ├── test_payments.py
│   ├── test_credit.py
│   └── ...
├── finance/             # expenses, cash movements, daily closing
├── dashboard/           # role-scoped figures (services only, no models)
├── web/                 # the screens (Stage 15)
│   ├── views.py  urls.py  access.py  lockout.py
│   ├── templatetags/ui.py     # fcfa, icons, badges, brand colours
│   ├── templates/web/         # base (app shell), auth_base, login,
│   │                          # pub_switch, dashboard, notifications,
│   │                          # settings, sales/ (list, detail, panel,
│   │                          # bar, receipt)
│   └── static/web/            # app.css, pos.js, htmx.min.js, icons
├── core/setup_services.py     # pub profile/brand, quick product, team
├── manage.py
├── .env                 # local secrets; do not commit
└── README.md
```

Update this section as the actual repository grows. Likely future app
areas include sales, payments, customers/credit, expenses, cash
management, reporting and notifications. Decide final app boundaries
before implementation.

## 5. Current data model

### `accounts`

-   Custom `User` extends `AbstractUser` and includes an optional phone
    number.
-   `PubMembership` links a user to a pub and assigns `OWNER`, `MANAGER`
    or `EMPLOYEE`.
-   A user/pub membership is unique.
-   At most one active owner membership per pub is enforced.

The configured user model is `accounts.User`. Do not casually replace or
change `AUTH_USER_MODEL` after data and migrations exist.

### `core`

-   `Pub` stores pub identity, address, phone, currency, timezone,
    language and active state.
-   `PubSetting` stores settings including default credit days,
    low-stock alerts and the negative-stock policy.
-   `AuditEvent` is an append-only record of sensitive actions: pub,
    actor, action name, object type and id, reason, before/after JSON and
    timestamp. Events are written by `core.audit.record_audit_event`
    inside the same transaction as the action (it refuses to run outside
    a transaction). Saving over, updating or deleting an event raises
    `AppendOnlyError`, and the admin shows events read-only.
-   The development database has one pub and one owner membership.

### `catalog`

Models include `Category`, `Unit`, `Product`, `ProductUnit` and
`ProductPriceHistory`.

Products are pub-scoped and can be inventory-tracked or non-inventory
products. Product units allow different purchase and selling units
through conversion factors.

Seeded units include bottle, can, carton, crate, glass, litre,
millilitre, pack, piece and shot. Categories and an initial product list
have been seeded; the recorded product count was 39 at the last
checkpoint.

Examples: - Heineken is purchased by crate and sold by crate or
individual bottle. - One Heineken crate contains 24 bottles. - Spirits
may be tracked in millilitres and sold as shots or glasses. - Open
bottles and partial measures require decimal quantities.

The seed catalogue is not a substitute for the pub's actual physical
inventory, purchase costs and selling prices. Those details must be
collected and verified with the owner.

### `inventory`

Current models:

-   `Supplier`
-   `Delivery`
-   `DeliveryItem`
-   `StockMovement`
-   `StockBalance`
-   `StockCount`
-   `StockCountItem`
-   `StockAdjustment`
-   `StockAdjustmentItem`
-   `StockIncident`

The stock movement ledger is the historical record of stock changes.
`StockBalance` is the current balance for efficient reads and must
remain consistent with the ledger. A database constraint
(`stock_balance_quantity_nonnegative`) guarantees a balance can never be
below zero. `PubSetting.allow_negative_stock` exists but is **not used by
any code**; if negative stock is ever allowed, the constraint must be
dropped and the services changed to honour the setting.

#### Movement types

-   `PURCHASE_RECEIPT`
-   `SALE`
-   `SALE_REVERSAL`
-   `BREAKAGE`
-   `WASTAGE`
-   `COMPLIMENTARY`
-   `STOCK_ADJUSTMENT`
-   `OPENING_STOCK`
-   `RETURN_TO_SUPPLIER`

Positive `quantity_delta` increases stock; negative `quantity_delta`
decreases stock. Database constraints enforce nonzero quantities and
valid movement direction.

#### Inventory valuation

The delivery receiving service updates weighted-average unit cost. Cost
is expressed per base stock unit, not per crate or carton. Keep this
convention consistent in future sales, margin and reporting
calculations.

#### Delivery workflow

A delivery has `DRAFT`, `RECEIVED` and `CANCELLED` statuses. It records
who created it and who received it, with a receiving timestamp.
Receiving creates purchase-receipt movements and updates balances. The
operation must be atomic and safe against duplicate processing.

#### Stock-count workflow and agreed permissions

A stock count snapshots expected quantities and stores physical counted
quantities. Statuses are `DRAFT`, `SUBMITTED`, `APPROVED` and
`RETURNED`.

  Action                                Owner   Manager   Employee
  ----------------------------------- ------- --------- ----------
  Create stock count                      Yes       Yes         No
  Enter physical counted quantities       Yes       Yes        Yes
  Submit stock count                      Yes       Yes         No
  Approve stock count                     Yes        No         No
  Return stock count                      Yes        No         No
  Receive a delivery                      Yes       Yes         No

An approval must verify that expected quantities have not become stale
since the count was prepared. Approval creates stock-adjustment
movements for variances and updates balances atomically. The submitter
must not approve their own submission.

**Implemented and tested:** role checks on delivery receiving, count
creation and submission; any active member may record counted quantities;
approval and return are owner-only; the submitter cannot approve their own
count; approval rejects a stale snapshot; `reviewed_by` / `reviewed_at`
are recorded on approval and return.

#### Stock incidents and adjustments

-   An active pub member can report an incident.
-   Reporting does not alter stock.
-   An owner or manager can create an adjustment request from an
    incident.
-   An owner or manager can submit an adjustment.
-   Only an owner can approve or return a submitted adjustment.
-   The creator/submitter cannot approve their own adjustment.
-   Approval creates the appropriate stock movement and updates the
    balance.
-   Returning requires a reason.
-   Cancelling a draft or returned adjustment requires a reason, records
    who cancelled it and when, and reopens its linked incident.
-   A conditional uniqueness constraint prevents more than one active
    adjustment for the same incident.

#### Audited actions

These write an `AuditEvent` in the same transaction: delivery received,
stock count approved (with per-product variances) and returned, stock
adjustment approved, returned and cancelled. Returns and cancellations
store the reason. Rejected actions write no event.

### `customers`

-   `Customer` has a name and a normalised Cameroon phone number
    (`+237XXXXXXXXX`, unique per pub), a status (`PENDING`, `APPROVED`,
    `BLOCKED`), a credit limit and a credit term in days. Database
    constraints keep the limit non-negative, the term at least one day,
    and require an approval timestamp for any customer who is not
    pending.
-   Services (`customers/services.py`): `register_customer` (any member),
    `approve_customer`, `set_credit_terms`, `block_customer` and
    `unblock_customer` (owner only, reasons required, audited), and
    `find_possible_duplicates` (same name or phone; never merges).
-   Customers are read-only in the admin so the owner-only rule and the
    audit trail always apply.

### `sales`

-   `Sale` is a bill. Status is `OPEN`, `COMPLETED` or `VOIDED`. Bill
    numbers are sequential per pub (`unique_sale_number_per_pub`).
    `total_amount` is kept equal to the sum of the lines by the
    services. Database constraints keep the status fields consistent
    (completed needs a timestamp; voided needs a reason).
-   `SaleItem` is one line. Product name, unit name, price and
    conversion factor are copied when the line is added, so catalogue
    changes never alter an existing bill. `stock_quantity` is the
    quantity in base stock units.
-   `Payment` is money received (`PAYMENT`) or given back (`REFUND`).
    Rows are never edited; corrections are refunds. Cash may be
    over-tendered (`amount_received`, `change_given`); mobile money and
    refunds are always exact. Database constraints enforce positive
    amounts, consistent change, a mobile reference and one use per
    confirmation code per network.
-   `Receipt` holds the unique, never-reused receipt number per pub,
    created when a bill is closed.
-   `Sale` also carries an optional `customer`, the `credit_amount`
    (the unpaid part at closing) and the `due_date`. A database
    constraint requires a customer and due date whenever there is
    credit.
-   `Payment.settlement` groups the rows created by one customer
    repayment that is spread over several credit bills. Only the first
    row carries the mobile-money reference and idempotency key.
-   `CreditWriteOff` records a debt the owner forgave on one bill.
    Never edited or deleted.

#### Credit workflow (`sales/credit_services.py`, `sales/credit_math.py`)

-   A customer's debt is never stored as a number. It is worked out
    from the bills, payments and write-offs: balance of a credit bill =
    total - net payments - write-offs. A bill is overdue when its
    balance is above zero and its due date has passed (in the pub's
    timezone).
-   `set_sale_customer` -- any member; open bills only.
-   `complete_sale_on_credit` -- manager or owner; shares the closing
    code with `complete_sale` so stock, receipt and audit behave the
    same; checks approval, overdue debt and limit under a customer lock;
    writes a `sale.credit_issued` audit event.
-   `record_repayment` -- any member; applied oldest bill first as
    payments on those bills; cash change is recorded once on the last
    row; idempotent.
-   `write_off_debt` -- owner only; reason required; audited.
-   `customer_statement` -- limit, amount owed, overdue amount,
    available credit and the unpaid bills.
-   Lock order is customer first, then bill, wherever both are locked.

#### Sale workflow (`sales/services.py`)

-   `open_sale` -- any active member; locks the pub row to allocate the
    number; an idempotency key makes retries safe.
-   `add_sale_item` / `remove_sale_item` -- open bills only, any active
    member, locked once net payments are above zero. Removals are
    audited.
-   `complete_sale` -- any active member; requires net payments equal to
    the total; checks stock for all lines together under row locks;
    creates `SALE` movements; issues the receipt number. If anything
    fails, nothing changes.
-   `void_sale` -- owner or manager only, reason required; creates
    `SALE_REVERSAL` movements at the original cost, refunds every
    payment by its own method, and writes an audit event.

#### Payment workflow (`sales/payment_services.py`)

-   `record_payment` -- any active member; open bills only; cannot
    exceed the balance due; idempotent.
-   `refund_payment` -- owner or manager only; reason required; open
    bills only (completed sales are refunded by voiding); audited.
-   `build_receipt` / `render_receipt_text` -- receipt data and the
    French WhatsApp-ready text. Local time uses the pub's timezone.

Sales, payments and receipts are read-only in the admin so that every
change goes through the services.

## 6. Current development status

### Implemented or completed at the last recorded checkpoint

-   [x] Django project and virtual environment set up.
-   [x] PostgreSQL database connection verified.
-   [x] Custom user model and pub membership foundation.
-   [x] Pub and pub settings models.
-   [x] Catalogue models, units, categories and initial product seed
    data.
-   [x] Product unit conversion foundation.
-   [x] Supplier and delivery models.
-   [x] Stock movement ledger and stock balance models.
-   [x] Delivery receiving service with atomic stock updates and
    idempotency protection.
-   [x] Stock-count workflow with role checks, stale-snapshot protection
    and review metadata.
-   [x] Stock incident reporting service.
-   [x] Stock adjustment request, approval, return and cancellation
    workflow.
-   [x] Database constraint: stock balance cannot be negative.
-   [x] Append-only audit trail for sensitive inventory actions.
-   [x] Sales: open bills, items at catalogue price, completion with
    stock movements, voids with stock reversal and audit trail
    (Stage 9).
-   [x] Payments: cash and mobile money, split payments, change,
    refunds, receipt numbers and a WhatsApp-ready receipt (Stage 10).
-   [x] Customers and credit: registration, owner approval and limits,
    credit sales, overdue blocking, repayments, write-offs and
    statements (Stage 11).
-   [x] 731 automated tests passing (full suite, Stage 19) on PostgreSQL, including database
    constraint tests and deliberate-bug checks on the permission,
    money and credit rules.
-   [x] Repository on GitHub (public: never commit `.env`, keys or real data).

### Current stage: Stage 15 --- screens and workflows

Stages 8 to 14 are complete. All business rules live in the services;
screens only call them. Stage 15 is built one workflow at a time.

**Approach (agreed):** Django templates with a little HTMX (vendored in
`web/static/web/htmx.min.js`), small plain JavaScript (`pos.js`), no
separate JavaScript app. French UI, tablets and Android phones, a PWA
manifest. Stage 16 adds a small offline queue for the sales screen only,
relying on idempotency keys.

**Done so far**

-   **15a** sign-in with lockout (5 failures per username, 5 minutes),
    pub switcher (session `pub_id`), sales screen: open note, tap
    products, pay (cash, MTN, Orange), close, receipt with WhatsApp
    share, void for managers and owners.
-   **15b** app shell: sidebar on desktop, icon rail on tablets, bottom
    tabs on phones; top bar with search and notification bell; round
    product badges; `/tableau-de-bord/` (role-scoped: owner everything,
    manager sales/open notes/low stock, employee own sales); `/notifications/`
    inbox with read/unread.
-   **15c** refinement: repeated taps show as one line with a minus and
    plus stepper (records stay separate for the audit trail); the sales
    screen uses the light `today_snapshot` instead of the full summary;
    "versus yesterday" chip, chart polish, ticket-style receipt.
-   **15d** deleting notes (`cancel_open_sale`, status `CANCELLED`):
    empty notes by anyone, notes with items by manager/owner with a
    reason and an owner notification, never after a payment; per-pub
    colours (`Pub.brand_accent`, `Pub.brand_dark`, validated for
    contrast); owner-only **Réglages** page (`/reglages/`): pub
    details and colours, quick-add product with opening stock and price
    history, team (add manager/employee, withdraw or restore access);
    first-steps checklist on the owner's dashboard; static files carry a
    `?v=` stamp so browsers never keep an old stylesheet.
- # Stage 15f — Le circuit serveuse → caisse

## Le flux
1. **La serveuse** ouvre une note et ajoute les articles. Elle appuie sur **« Envoyer à la caisse »**.
   Cela crée un **bon de commande numéroté** (n° par bar) avec *seulement les nouveaux articles*.
   Elle peut continuer à ajouter à la même note : le prochain envoi crée un nouveau bon.
2. **La caissière** voit le bon dans **« Bons à imprimer »** (la liste se met à jour toute seule toutes les 10 s), l'imprime et le remet à la serveuse, qui le porte au bar.
3. Quand le client veut payer, la caissière imprime la **facture provisoire** (« NON ACQUITTÉE », sans numéro propre, montrant le n° de note et le total). La serveuse la remet au client. Chaque impression est comptée et enregistrée ; une réimpression est marquée « DUPLICATA ».
4. Le client paie : la caissière enregistre **un ou plusieurs paiements** (espèces, MTN, Orange) puis **clôture la note**. Le **reçu** est la facture définitive (ticket 80 mm ou A4, ou partage WhatsApp).

## Qui peut quoi
| | Serveur(se) | Caissier(ère) | Gérant / Admin |
|---|---|---|---|
| Ouvrir une note, ajouter, **envoyer à la caisse** | oui (ses notes) | oui | oui |
| Retirer un article **non envoyé** | oui | oui | oui |
| Retirer un article **déjà envoyé** | **non** | oui, avec motif (journalisé) | oui, avec motif |
| Encaisser, clôturer, imprimer bons et facture provisoire | **non** | oui | oui |
| Vente à crédit, remboursement, annulation | non | non | oui |
| Voir les notes des autres | **non** (seulement les siennes) | toutes | toutes |

La serveuse voit l'état de chaque note : *À envoyer · Envoyée en caisse · En attente de paiement · Payée*, et le total de **ses** ventes (les notes qu'elle a ouvertes, même clôturées par la caissière).

## Paiement partagé (ex. addition de 4 000)
2 000 en espèces, puis 2 000 par MTN ou Orange avec sa référence : deux paiements sur la même note. La note ne se clôture qu'une fois le total réglé ; le reçu liste les deux paiements. Le stock ne sort qu'à la clôture.

## Impression
Depuis le navigateur, sans logiciel : boutons **Ticket 80 mm** / **A4** (le choix est mémorisé sur l'appareil), **Imprimer**, **WhatsApp**. Noir sur blanc, adapté aux imprimantes thermiques. Le bon de commande n'affiche aucun prix.
Astuce tablette : dans la boîte d'impression, choisir l'imprimante de tickets ; si elle a des marges, régler « Marges : aucune ».

## Changements techniques
- Nouveau rôle `CASHIER` (« Caissier(ère) ») ; `EMPLOYEE` s'affiche « Serveur(se) ». Le propriétaire crée une caissière dans **Réglages → Équipe**.
- Modèle `OrderSlip` ; `SaleItem.order_slip` ; `Sale.provisional_print_count` / `provisional_printed_at`.
- Services : `sales/order_services.py` (`send_order`, `pending_slips`, `print_slip`, `provisional_invoice`, `note_status`), `sales/roles.py`.
- `record_payment` et `complete_sale` : caissier, gérant, administrateur seulement. Une serveuse ne peut agir que sur ses propres notes.
- Tableau de bord : « ses ventes » = notes ouvertes par la serveuse.
- Audit : `order.sent`, `order.slip_printed`, `invoice.provisional_printed`, et retrait d'un article envoyé (avec motif).
- **Migrations** : `accounts/0004_cashier_and_order_slips`, `sales/0005_cashier_and_order_slips`.

## Limites connues
- Les messages d'erreur de certains services restent en anglais.
- L'impression passe par la boîte de dialogue du navigateur (pas d'impression silencieuse ESC/POS).
- Le bon et la facture provisoire ne sont pas des documents fiscaux (pas de NIU/TVA).

**Screens built after 15f:** expenses and cash movements, daily closing,
catalogue, deliveries and stock, stock counts and incidents (see the
stage notes below). Still to do: the offline queue for the sales screen,
then security, backups and deployment.


# Stage 16 — Dépenses et mouvements d'argent

Les règles (seuil, approbation, annulation, soldes) existaient depuis l'étape 13. Cette étape ajoute le rôle de la caissière, l'approbation par le gérant, l'alerte du propriétaire, le rapport par catégorie et les écrans.

## Qui peut quoi
| | Serveur(se) | Caissier(ère) | Gérant | Administrateur |
|---|---|---|---|---|
| Voir la page Dépenses | non | ses propres saisies | tout | tout |
| Saisir une dépense / un mouvement | non | oui | oui | oui |
| Approuver ou refuser | non | non | ce que la **caissière** a saisi (jamais ses propres saisies) | tout |
| Annuler (avec motif) | non | non | oui | oui |
| Soldes par source, rapport par catégorie | non | non | oui | oui |
| Seuil d'approbation, nouvelles catégories | non | non | non | oui |

## Règles
- **Seuil** (20 000 FCFA par défaut, modifiable par le propriétaire) : au-dessus, une dépense ou un retrait/dépôt saisi par la caissière ou un gérant **attend une approbation** et n'est **pas compté** tant qu'il n'est pas approuvé. Une **référence** (n° de reçu) est obligatoire au-dessus du seuil.
- Une dépense payée en **espèces** diminue l'argent de la caisse ; payée par MTN ou Orange, elle diminue ce solde-là.
- **Jamais de modification ni de suppression** : une erreur s'annule avec un motif, les deux lignes restent visibles et dans le journal d'audit.
- **Mouvements** : fond de caisse, argent ajouté, argent retiré, dépôt en banque, transfert entre sources. Un motif est obligatoire.
- Le propriétaire reçoit une alerte pour tout mouvement **approuvé de plus de 50 000 FCFA** saisi par quelqu'un d'autre (si le mouvement attend déjà son approbation, il reçoit la demande d'approbation à la place).
- Une double validation du formulaire n'enregistre qu'une seule fois.

## Écrans
- **Dépenses** (menu « Caisse ») : soldes Espèces / MTN / Orange, période (aujourd'hui, 7 jours, 30 jours), **dépenses par catégorie**, liste « en attente d'approbation » avec Approuver / Refuser, dernières dépenses et derniers mouvements, réglages du propriétaire.
- **Nouvelle dépense** et **Argent dans la caisse** : formulaires courts, tablette et téléphone.

## Changements techniques
- `finance/services.py` : `RECORDERS`, `_require_approver`, `can_decide`, `expense_report`, alerte `LARGE_MOVEMENT`.
- `web/money_views.py`, 5 URL `depenses/…`, gabarits `web/money/*`, styles de l'étape 16 dans `app.css`.
- Messages d'erreur de ces écrans traduits en français.
- Pas de migration.

## Limites connues
- Pas de photo de reçu (attend le stockage des fichiers) ; seule la référence est saisie.
- Les catégories ne peuvent pas encore être désactivées depuis l'écran (le service existe).
- La clôture de caisse journalière (déjà codée côté services) n'a pas encore d'écran : c'est l'étape suivante.


# Stage 17 — Clôture de caisse

Écran de clôture journalière (« Clôture de caisse »), menu Caisse, gérant et propriétaire seulement.

## Règles
- **Comptage à l'aveugle** : le montant attendu reste caché tant que les montants comptés (espèces, MTN, Orange) ne sont pas saisis.
- Tout écart exige un motif. **Tolérance** : 1 000 FCFA par défaut, modifiable par le propriétaire (`PubSetting.closing_tolerance`).
- Une note ouverte bloque la clôture (liens vers les notes). Dépenses et mouvements en attente : simple avertissement.
- Le propriétaire est notifié à chaque clôture (alerte si écart au-delà de la tolérance), peut relire les clôtures signalées et **rouvrir la dernière clôture**.
- La feuille de clôture s'imprime en 80 mm ou A4 et se partage par WhatsApp. Le fond de caisse passe par le mouvement « Fond de caisse ».

## Changements techniques
- `finance/closing_services.py`, `finance/closing_print.py`, `web/closing_views.py`, gabarits `web/closing/*` et `web/print/closing.html`.
- Migration `core/0006_pubsetting_closing_tolerance`.

# Stage 18a — Catalogue

Menu Catalogue > Produits, **propriétaire et gérant seulement** (les autres rôles voient le catalogue sur l'écran de vente).

## Règles
- Produits **jamais supprimés**, seulement désactivés (motif obligatoire ; refusé si le produit est sur une note ouverte) ou réactivés.
- Plusieurs unités par produit avec un facteur de conversion (1 caisse = 24 bouteilles) ; le facteur ne se modifie plus après création.
- **Changement de prix** : motif obligatoire, historique complet (qui, quand, pourquoi). Les notes ouvertes gardent le prix vendu. Le propriétaire est notifié si un gérant change un prix de plus de 20 %.
- Photo facultative (appareil photo ou galerie), contrôlée comme vraie image, 8 Mo au plus, réduite à 640 px.
- Catégories : ajouter, renommer, activer/désactiver (refusé s'il reste des produits actifs).
- Seuil de réapprovisionnement par produit (alerte de stock bas existante).

## Changements techniques
- `catalog/services.py`, `web/catalog_views.py`, gabarits `web/catalog/*`. Pas de migration.
- **À la main** dans `config/settings.py` : `MEDIA_URL = 'media/'` et `MEDIA_ROOT = BASE_DIR / 'media'` ; dans `config/urls.py` : `static(settings.MEDIA_URL, ...)` quand `DEBUG`. `media/` est dans `.gitignore`. Le service des photos en production reste à décider.

# Stage 18b — Fournisseurs, livraisons et page Stock

## Règles
- **Fournisseurs** : ajout, modification, désactivation (refusée s'il y a un brouillon), historique des livraisons. Pas de suivi des dettes fournisseurs.
- **Livraisons** : brouillon (propriétaire, gérant ou caissière) → prix d'achat (gérant/propriétaire) → « Réceptionner » (gérant/propriétaire). Une livraison reçue ne se modifie jamais (corrections par ajustement de stock) ; un brouillon se modifie ou s'annule avec un motif. La caissière ne voit que ses brouillons et jamais les coûts.
- **Paiement facultatif** à la réception : espèces, MTN, Orange créent une dépense « Approvisionnement » (les espèces diminuent la caisse) ; « À crédit » est seulement noté.
- Le prix d'achat met à jour le coût moyen pondéré.
- **Page Stock** (gérant/propriétaire) : quantité, valeur, coût moyen, alertes stock bas et rupture. Un produit à zéro peut encore se vendre.

## Changements techniques
- `inventory/purchasing.py`, `web/stock_views.py`, gabarits `web/stock/*`. Pas de migration.

# Stage 19 — Inventaire, incidents, corrections et pertes

## Règles
- **Inventaire** (gérant/propriétaire) : tout le stock ou une catégorie, comptage à l'aveugle, motif obligatoire pour chaque écart, feuille de comptage A4. Un seul inventaire ouvert à la fois ; annulation avec motif.
- Une **perte importante** (total au-dessus de 20 000 FCFA ou un produit manquant de plus de 10 %, seuils modifiables par le propriétaire) est envoyée au propriétaire, qui valide ou renvoie. Sinon le gérant valide.
- L'inventaire s'applique comme une **différence** par rapport au stock au moment de la validation : les ventes faites pendant le comptage sont conservées.
- **Casse et pertes** (tous les rôles) : casse, renversé, périmé, offert, personnel, vol suspecté, autre. Le signalement d'une serveuse ou d'une caissière attend un gérant ; celui d'un gérant ou du propriétaire s'applique tout de suite. Vol suspecté : le propriétaire est notifié.
- **Correction manuelle** (+/−, motif obligatoire) depuis la fiche d'un produit sur la page Stock, avec l'historique des mouvements.
- **Pertes** (gérant/propriétaire) : total mensuel des pertes et des consommations offertes ou du personnel, par type et par produit.

## Changements techniques
- `inventory/stocktake.py`, `web/stocktake_views.py`, gabarits `web/stocktake/*` et `web/print/count_sheet.html`.
- Migrations `core/0007` (deux seuils) et `inventory/0012` (nouveaux types de perte, statut « Annulé » d'un inventaire).
- Les anciens services d'ajustement par approbation (`inventory/services.py`) existent toujours mais ne sont pas utilisés par les écrans.

## Limites connues (étapes 17 à 19)
- Pas de photo sur les incidents ni sur les reçus ; pas de suivi des dettes fournisseurs.
- `allow_negative_stock` n'est pas appliqué.
- Messages d'erreur de certains services encore en anglais (les écrans traduisent les leurs).
- Pas d'inscription publique ; l'impression passe par la boîte de dialogue du navigateur.


**Settings edits made by hand (not in the zips):** `config/settings.py`
adds `'finance'`, `'dashboard'`, `'web'` to `INSTALLED_APPS` and, at the
end, `LOGIN_URL = 'web:login'`, `LOGIN_REDIRECT_URL = 'web:pub_switch'`,
`SESSION_COOKIE_AGE = 60*60*12`, `SESSION_SAVE_EVERY_REQUEST = True`;
`config/urls.py` adds `path('', include('web.urls'))`.

**Known gaps:** service error messages are still English; product photos
and a pub logo need `MEDIA_URL`/`MEDIA_ROOT` (and static serving in
production, for example WhiteNoise); settings and quick-add are
owner-only; products added from the screen are single-unit (crates and
glasses come with the catalogue screens); no public sign-up (pubs are
created by the operator); `allow_negative_stock` is not yet honoured.

**Stage 14 rules (apps `core`, `dashboard`, plus hooks in other apps):**

-   In-app inbox only (`core.Notification`, read/unread). Alerts go to the
    active owner(s) of the pub, are created in the same transaction as the
    event, and a dedupe key stops the same alert being sent twice to the
    same person. WhatsApp, SMS or email can be added later once a
    provider is chosen.
-   Alerts: expense or movement waiting for approval; customer waiting
    for approval; stock count or adjustment submitted; sale voided;
    refund; credit write-off; credit given; closing flagged or reopened;
    low stock; overdue credit. Normal sales send nothing. An owner's own
    expense or movement above the threshold is approved at once and sends
    no approval alert.
-   Low stock uses the new optional `Product.reorder_level`: one alert per
    drop, no repeat until the product has been restocked and drops again.
    `PubSetting.low_stock_alert_enabled` turns alerts off.
-   Overdue credit: `python manage.py send_overdue_credit_alerts` (run it
    nightly). One alert when a debt becomes overdue, then weekly while
    unpaid; repeat runs send nothing new. Nothing is sent to customers.
-   `dashboard_summary(range)` ranges: today (since the last closing, or
    00:00 pub time if none), yesterday, last 7 days, last 30 days, custom
    (max 366 days). Owner sees everything (sales, payments by method,
    refunds, credit given, repayments, expenses, expected balances, open
    bills, credit outstanding and overdue, closing status, voids,
    sensitive actions, low stock, review count, unread alerts). Manager
    sees sales, open bills and low stock. Employee sees only own sales.
    Gross sales exclude voided bills; payments, credit, repayments and
    refunds are reported separately. Figures are computed from the
    records on each call, never stored.
-   `review_queue()` (owner only): pending expenses and movements,
    flagged closings, submitted stock counts and adjustments, pending
    customers. Items leave the list once acted on.
    `review_closing()` marks a flagged closing as reviewed (audited).
-   Known limits: no push, WhatsApp, SMS or email delivery yet; no
    "last successful sync" (Stage 16); the dashboard recomputes credit
    positions per customer, which is fine at pub scale but should be
    cached if the customer list grows large.

**Stage 13 rules (in the `finance` app, `closing_services.py`):**

-   A manager or owner closes the day by entering the counted Cash, MTN
    MoMo and Orange Money amounts. The system shows the expected amount,
    the counted amount and the difference for each source.
-   The period runs from the previous closing to now (not midnight to
    midnight), so a late night is one period. The first closing covers
    everything so far.
-   Each source starts from what was actually counted at the last
    closing, so a shortage is recorded once and does not repeat.
-   Any difference needs a reason. A difference above 1,000 FCFA
    (`SMALL_DIFFERENCE`) flags the closing for owner review and writes a
    `daily_closing.flagged` audit event.
-   Open bills block closing. Pending expenses and movements do not, but
    are listed and are not counted until approved; if approved later,
    they count in the next period.
-   The figures of the period (sales, credit given, repayments, refunds,
    expenses by category, movements, pending items) are frozen into the
    closing. A closing is never edited.
-   Only the owner can reopen, and only the latest closing, with a
    reason (audited). A new closing then covers the same period.
-   `preview_closing()` shows the expected figures without saving.
-   Known limits: no DRAFT/SUBMITTED/APPROVED workflow (the manager
    closes directly and the owner reviews flagged closings); stock
    counts are not part of the closing; a payment saved at the exact
    moment of closing could fall between two periods (open bills block
    closing, which makes this unlikely).

**Stage 12 rules (new `finance` app):**

-   Default expense categories (owner can add or deactivate): Salaires,
    Électricité et eau, Loyer, Transport, Nettoyage et fournitures,
    Réparations et entretien, Casse et pertes, Autre. Seed with
    `python manage.py load_initial_expense_categories`.
-   Only a manager or owner records an expense; an employee cannot.
-   Each expense has a source (Cash, MTN MoMo or Orange Money), a
    description and an optional reference. A reference is required above
    the approval threshold.
-   The owner sets the approval threshold (`PubSetting`, default
    20,000 FCFA, changes are audited). At or below it, a manager's
    expense counts at once. Above it, it is PENDING until the owner
    approves it, and nothing counts as spent until then. The owner may
    reject with a reason. An owner's own expense is approved at once.
-   Nothing is edited or deleted. A mistake is corrected by a REVERSAL
    plus the right entry (`correct_expense`), with a reason, audited.
-   `CashMovement` covers opening float, money added or removed, bank
    deposits and transfers between sources. Money going out above the
    threshold needs the owner; reversals work as for expenses.
    *(Rules for these were proposed by the developer, not yet confirmed
    by the owner.)*
-   Balances are derived, never stored: `money_position()` gives each
    source's opening, sales in, refunds out, expenses out, movements and
    closing for any pub-timezone day or range, and flags negative
    balances without blocking them. An expense counts on the day it is
    approved.

### Migration checkpoint

Applied through `inventory 0012`, `core 0007`, `catalog 0002`, `customers 0001`,
`finance 0003` and `sales 0003`. Verify the actual
state with `python manage.py showmigrations` before generating or
applying further migrations.

## 7. Proposed development roadmap

The stages below are a **proposed forward plan**, not a claim that all
stage names or details were previously finalized. Reorder them if
implementation or business discovery reveals dependencies.

### Stage 8 --- Finish inventory safely

**Status: complete** (see section 6).

**Objective:** make inventory workflows secure, testable and reliable
before connecting them to sales.

Work: - Finish role and membership checks for delivery and stock-count
services. - Add stock-count review metadata. - Test delivery receipt,
duplicate receipt protection and weighted-average cost. - Test
stock-count creation, counting, submission, return, approval and
stale-snapshot rejection. - Test incident reporting, adjustment
creation, approval, return and cancellation. - Verify referenced pub,
product, unit, delivery and user membership belong together. - Verify
stock cannot go negative unless an explicit approved business rule
permits it. - Add audit events for sensitive actions if a shared audit
mechanism does not yet exist. - Reconcile balances against the movement
ledger in tests.

**Exit criteria:** inventory tests pass against PostgreSQL; unauthorized
users are rejected; retries do not create duplicate movements; balances
and ledger entries agree.

### Stage 9 --- Sales and billing foundation

**Status: complete** (see sections 2 and 5). Partly-paid and credit
states are deliberately left to Stage 11.

**Objective:** create sales without compromising stock or financial
records.

Work: - Design `Sale`, `SaleItem` and sale status transitions before
building screens. - Support item selection, quantity, selling unit, unit
price, table/customer reference and staff member. - Snapshot product
name, unit, quantity, conversion and price on each sale item so
historical bills do not change when the catalogue changes. - Define
open/draft, completed, partially paid, credit and void/reversed
states. - Support open bills/tabs and adding items to an existing open
bill. - Prefer reversal/correction records over rewriting completed
transactions. - On completion, create stock movements in the same
transaction as the sale state transition. - Use row locks and
idempotency keys to prevent two devices completing the same sale
twice. - Validate product availability and stock at completion. - Define
what happens when connectivity is lost during a sale; never treat a
client-side success as a server-confirmed sale.

Keep sale, sale items, payments and stock movements as related but
distinct records. A sale can be unpaid, partially paid or paid; stock,
revenue and receivables must remain distinguishable.

**Exit criteria:** sales can be opened, updated while open, completed
once and reversed with auditable stock reversal; retries do not
duplicate transactions.

### Stage 10 --- Payments and receipts

**Status: complete for cash and mobile money recorded by staff.** Not yet
built: pending/failed mobile-money states (payments are recorded as
confirmed by staff), tax fields, and printable/PDF receipts (Stage 15).
Verify Cameroon receipt and fiscal requirements with a local accountant
before production.

**Objective:** track how money is received independently from what was
sold.

Work: - Create payment records linked to a sale or customer account as
appropriate. - Support Cash, MTN MoMo and Orange Money. - Support split
payments. - Store amount, method, timestamp, receiving user,
reference/transaction identifier and status. - Do not store payment
credentials. - Define pending, failed, reversed and confirmed
mobile-money states. - Define overpayment, change, refund and
customer-credit-balance behavior. - Define receipt numbering, business
identity fields, tax fields and French receipt content. - Generate
printable and shareable receipts. - Verify Cameroon-specific fiscal and
receipt requirements with a qualified local accountant or authority
before production.

**Exit criteria:** payment totals reconcile to sales; pending/failed
payments are not treated as received; receipts show correct totals and
payment breakdowns.

### Stage 11 --- Customers and credit

**Status: complete** (see sections 2 and 5). Not yet built: notifying
the owner of sensitive credit actions (they are in the audit trail;
notifications arrive in Stage 14), overdue reminders, and phone numbers
outside Cameroon (only +237 numbers are accepted).

**Objective:** provide controlled customer credit and accurate debt
tracking.

Work: - Add customer records with name, normalized phone and relevant
notes. - Detect likely duplicates but never silently merge customers. -
Store credit authorization, limit, terms and active/blocked status. -
Record credit sales as receivables. - Record repayments as separate
receipt events, not new sales. - Calculate outstanding balances from
auditable transactions or a carefully maintained ledger. - Enforce
limits and overdue blocks on the server inside transactions. - Define
who can authorize customers, change limits, issue credit, waive debt and
record repayments. - Notify the owner about sensitive credit actions. -
Test partial repayments, multiple repayments, over-limit attempts,
overdue accounts and reversals.

**Exit criteria:** every credit balance is explainable from
transactions; limits and overdue rules cannot be bypassed by frontend or
concurrent requests.

### Stage 12 --- Expenses and cash movements

**Status: complete** (see section 6). Not yet built: photo upload for
proof (only a reference text is stored), and owner notifications for
pending approvals (Stage 14).

**Objective:** record operational spending and other till movements.

Work: - Create expense categories such as salaries, electricity,
transport, breakage and other operating costs. - Record amount, method,
date/time, category, description, user and optional supporting
reference/photo. - Distinguish expenses from supplier purchases and
stock receipts. - Track cash movements not represented by sales or
expenses: opening float, cash added/removed, bank deposits and
corrections. - Require reasons and suitable permissions for
corrections. - Keep Cash, MTN MoMo and Orange Money balances distinct.

**Exit criteria:** every till/mobile-money movement has a source and is
counted exactly once.

### Stage 13 --- Daily closing and reconciliation

**Status: complete in a simpler form** (see section 6). Closing is done
directly by a manager or owner with owner review of flagged closings,
rather than the full DRAFT/SUBMITTED/RETURNED/APPROVED cycle described
below. Add that cycle later if the owner wants every close approved.

**Objective:** let the manager submit a complete daily close for owner
review.

Work: - Define the business day and cutoff in `Africa/Douala`. - Record
opening float and expected amounts by payment channel. - Document the
cash formula:

`Opening float + cash sales + cash credit repayments - cash expenses + other cash movements`

-   Reconcile MTN MoMo and Orange Money separately.
-   Capture counted amounts and differences by channel.
-   Include stock checks or stock-count references where required.
-   Store totals and source references used at submission so later
    changes cannot rewrite a historical close.
-   Use DRAFT, SUBMITTED, RETURNED and APPROVED states.
-   Lock submitted closings against ordinary edits.
-   Manager submits; owner approves or returns with a reason.
-   Reopening an approved close requires owner authorization and an
    audit trail.
-   Define treatment of late offline transactions and transactions
    recorded after closing.

**Exit criteria:** a close can be reproduced from underlying records;
discrepancies are visible; approvals and reopenings are audited.

### Stage 14 --- Owner dashboard, reporting and notifications

**Status: complete** (see section 6). Cash expected comes from the
closing logic; "counted" appears at closing time. Delivery by WhatsApp,
SMS or email and the last-sync time are not built yet.

**Objective:** provide operational visibility, especially on the owner's
phone.

Initial dashboard: - Today's sales. - Sales by payment method. - Cash
expected and counted. - Stock levels and low-stock alerts. - Open
bills/tabs. - Credit outstanding and overdue customers. - Expenses. -
Voids, reversals, edits and sensitive actions. - Daily closing status. -
Last successful synchronization time.

Work: - Define every metric before implementing queries. - Use
pub-scoped queries and appropriate indexes. - Avoid expensive historical
calculations on every page load. - Show timestamps in the pub
timezone. - Distinguish gross sales, payments received, credit issued,
repayments and refunds. - Build owner review queues and notifications. -
Avoid duplicate notifications on retries.

**Exit criteria:** dashboard metrics reconcile with source records and
are correctly scoped to the pub and business day.

### Stage 15 --- User interface and operational workflows

**Objective:** make the system practical for staff using tablets and
phones.

Work: - Build French screens for catalogue, deliveries, sales, open
bills, stock counts, incidents, expenses, credit and closing. - Optimize
POS for touch screens and fast repeated actions. - Avoid dense
desktop-only tables on mobile. - Display clear validation errors and
confirmations for sensitive actions. - Show the current user and role. -
Hide unavailable actions in the UI, but enforce permissions in backend
services too. - Include product photos where useful. - Provide
printable/shareable receipts and useful loading, empty and error
states. - Test on actual Android devices and likely printers.

**Exit criteria:** staff can complete real workflows on target devices
without relying on Django admin.

### Stage 16 --- Offline resilience and synchronization

**Objective:** handle unreliable internet without duplicate or
contradictory records.

This is a major architecture stage, not just a visual feature.

Work: - Decide which operations may happen offline and which require
server approval. - Use a PWA/service worker for the application shell
and permitted static assets. - Store offline drafts and an outbound
action queue locally using appropriate browser storage. - Give each
queued operation a stable UUID/idempotency key. - Make server endpoints
idempotent and revalidate every queued action during synchronization. -
Track queued, syncing, synced, rejected and needs-attention states. -
Display last successful sync time and unsynchronized action count. -
Define conflict policies for stock, pricing, credit, permissions and
open bills. - Never claim an owner approval or payment confirmation
before server confirmation. - Keep approvals, stock adjustments,
credit-limit changes and daily-close approval server-authoritative. -
Test duplicate sync, out-of-order sync, expired sessions, device
restart, lost connectivity mid-request and concurrent stock changes.

Offline sales need an explicit policy for stock reservation and conflict
resolution. Do not silently accept negative stock or overwrite another
device's work to make offline mode appear seamless.

**Exit criteria:** queued actions synchronize safely, retries do not
duplicate records, conflicts are visible and recoverable, and
server-authoritative actions remain protected.

### Stage 17 --- Security, audit, backups and production deployment

**Objective:** prepare for real business data and production operation.

Work: - Review authentication, password policy, session security and
account recovery. - Enforce pub scoping in every query and service. -
Enforce permissions in backend code, not only templates or JavaScript. -
Add an append-only audit trail for sensitive actions: actor, action,
object, timestamp, reason and relevant before/after values. - Review
file-upload validation and image size/type limits. - Configure HTTPS,
secure cookies, allowed hosts, CSRF and CORS correctly. - Store secrets
in the hosting provider's secret manager/environment. - Configure
PostgreSQL backups and test restoration. - Define retention and access
policies for receipts and uploads. - Add error monitoring, structured
logs and uptime checks. - Test migrations against staging before
production. - Create rollback and incident-response procedures. - Verify
hosting region, privacy obligations and Cameroon business/tax
requirements with qualified local advice.

**Exit criteria:** tested restore, secure production configuration,
monitoring and documented recovery procedure.

### Stage 18 --- Pilot, training and iterative improvement

**Objective:** validate the system with the real pub team.

Work: - Load verified products, units, costs, selling prices and opening
stock. - Reconcile opening stock physically before going live. - Create
owner, manager and employee accounts with least-privilege roles. - Train
staff using realistic scenarios. - Run a pilot and compare PubPilot
records with existing records. - Record issues with reproduction steps,
expected result and actual result. - Fix financial and stock
discrepancies before expanding usage. - Keep a manual fallback procedure
for outages. - Do not remove the old process until the owner trusts
reconciliation results.

**Exit criteria:** the owner signs off on sales, stock, payments and
closing accuracy after a controlled pilot.

## 8. Engineering rules

### Data integrity

-   Use `DecimalField` for money and measured quantities. Never use
    floating point for financial calculations.
-   Use timezone-aware datetimes and the pub timezone for business-day
    logic.
-   Use UUIDs for important business records where consistent with
    existing conventions.
-   Use database constraints for invariants that must hold even if
    application code has a bug.
-   Validate pub boundaries for products, suppliers, deliveries, sales
    and customers.
-   Use `transaction.atomic()` for workflows that update multiple
    related records.
-   Use `select_for_update()` when concurrent operations can change the
    same record or balance.
-   Use stable idempotency keys for retryable operations.
-   Never rely on frontend validation for security or data integrity.

### Ledgers and corrections

-   Treat stock movements as an append-only ledger.
-   Treat payments and cash movements as auditable financial events.
-   Do not delete or rewrite completed sales, payments, stock movements
    or approved closings.
-   Correct mistakes through reversal/correction records with reasons
    and actor metadata.
-   Keep current balances transactionally consistent with the underlying
    ledger and test that consistency.
-   Never count a credit repayment as new sales revenue.

### Permissions and approvals

-   Every service accepting a user must verify active membership in the
    relevant pub.
-   Check roles in service/API code.
-   Do not rely on hidden buttons or frontend route protection.
-   Prevent self-approval where independent review is required.
-   Require reasons for returns, cancellations, reversals and sensitive
    corrections.
-   Record who acted and when.
-   Make owner approval queues visible and actionable.

### Testing

-   Write tests alongside each service.
-   Test success, unauthorized users, invalid state transitions,
    duplicates, boundary values, cross-pub access and concurrency where
    relevant.
-   Use database-backed tests for row locks and constraints; SQLite does
    not reproduce all PostgreSQL behavior.
-   Run focused tests during development and the full suite before
    release.
-   `python manage.py check` checks Django configuration; it does not
    prove business logic is correct.

### Separation of responsibilities

-   Put business rules in service functions or a clearly defined domain
    layer.
-   Keep views/API endpoints thin: parse input, call services and return
    responses.
-   Keep templates and JavaScript responsible for presentation, not
    authoritative business rules.
-   Use serializers/forms for input validation, but enforce critical
    invariants in services and database constraints too.
-   Keep mobile-money, messaging and printing integrations behind
    adapters so providers can change.

## 9. Known setbacks and lessons

1.  **PostgreSQL row-locking with nullable joins:**
    `select_for_update()` combined with `select_related()` over a
    nullable relation can cause PostgreSQL to reject the query.
    Adjustment approval was changed to
    `select_for_update(of=("self",))`. Apply the same pattern to
    stock-count approval where the query joins nullable `submitted_by`.
2.  **Authorization gaps in services:** some inventory services
    initially accepted a user without verifying active membership and
    role. Every user-facing service must enforce authorization
    explicitly.
3.  **Migration discipline:** model changes require migrations. Review
    generated migrations and apply them deliberately. Do not edit
    already-applied migration files to rewrite history.
4.  **Test coverage is incomplete:** adjustment workflow tests exist,
    but delivery and stock-count workflows need broader coverage. The
    latest added test needs a fresh run.
5.  **Python version compatibility:** this project uses Python 3.14.5.
    Check package support before adding dependencies. A separate older
    project encountered a Pillow build issue on Python 3.14, so verify
    compatible wheels rather than assuming installation will work.
6.  **Business data still needs verification:** seeded products are not
    the pub's verified inventory, purchase costs, selling prices or
    opening quantities.
7.  **Offline behavior is a consistency challenge:** connectivity
    affects sales, stock, payments and approvals. Plan around
    idempotency and conflict handling rather than adding offline
    behavior as an afterthought.

8.  **Model fields without a migration:** `StockCount.reviewed_by` and
    `reviewed_at` were added to the model and services but no migration
    was created, so approving or returning a count would have failed on a
    real database. Fixed by `inventory 0010`. Run
    `python manage.py makemigrations --check --dry-run` before every
    commit; it must report no changes.
9.  **Never extract a zip over a migrations folder:** extracting archives
    with `Expand-Archive -Force` replaced the whole `inventory/migrations/`
    folder and deleted earlier migrations from the working copy. Recovery:
    `git restore inventory/migrations`. Copy single files into place
    instead, and check `git status` for `deleted:` lines before
    committing.

10. **Closing a bill needed payment first:** once payments became
    mandatory, every existing test that closed a bill had to pay first.
    Mutation checks (temporarily breaking a rule) confirmed the new
    tests catch an unpaid close, an employee refund, overpayment and a
    missing refund on void.

11. **Repayments spread over several bills vs. one-use mobile-money
    codes:** a single repayment can settle several credit bills, but a
    confirmation code may only be used once. Solved by storing the code
    and idempotency key on the first payment row only, and grouping the
    rows with `Payment.settlement` (the database constraint allows a
    blank reference only inside a settlement).

12. **New HTML with an old stylesheet:** after an update the browser kept
    the cached `app.css`, so the plus/minus stepper stacked vertically
    and the pub name sat beside the page title. Fix: `{% static_v %}`
    adds `?v=<file time>` to the stylesheet and scripts. After a
    front-end update, press Ctrl+Shift+R once.

13. **Payment-method colours on the wrong button:** `nth-child` counted
    the fieldset `legend`, so Cash took MTN's colour. Use
    `nth-of-type` on the labels.

When a new setback occurs, record the symptom, root cause, fix, affected
files/migrations and regression test here.

## 10. Local setup

These instructions reflect the recorded Windows environment. Adjust if
the machine changes.

### 10.1 Open PowerShell in the project directory

``` powershell
cd C:\Users\user\PycharmProjects\pubpilot
```

### 10.2 Activate the virtual environment

``` powershell
.venv\Scripts\Activate.ps1
```

The prompt should begin with `(.venv)`. If PowerShell blocks activation,
follow the machine's approved execution-policy procedure rather than
changing security settings blindly.

### 10.3 Install dependencies

If `requirements.txt` exists:

``` powershell
python -m pip install -r requirements.txt
```

Keep dependency records updated and consider pinning tested versions for
reproducible deployments.

### 10.4 Configure environment variables

Copy `.env.example` to `.env` and fill in real values. `.env` is ignored
by git; never commit it. Keep `.env.example` limited to placeholders. Do
not put real credentials in the README.

### 10.5 Apply migrations and check the project

``` powershell
python manage.py migrate
python manage.py check
```

### 10.6 Run the development server

``` powershell
python manage.py runserver
```

Open the local address printed by Django. Stop the server with `Ctrl+C`.

### 10.7 Run tests

All tests:

``` powershell
python manage.py test
```

Inventory app:

``` powershell
python manage.py test inventory
```

A specific class, if it exists with this exact name:

``` powershell
python manage.py test inventory.tests.StockAdjustmentWorkflowTests
```

### 10.8 Create and apply migrations

After a model change:

``` powershell
python manage.py makemigrations
python manage.py migrate
```

Review the generated migration before applying it. Then verify:

``` powershell
python manage.py showmigrations
python manage.py check
```

Do not delete migration files or reset the database as a routine fix.

## 11. Recommended workflow for every development task

1.  Confirm the business rule: who acts, what is allowed and what
    happens on failure.
2.  Inspect existing models, services, migrations, tests and settings
    before editing.
3.  Design data changes: fields, relationships, constraints, indexes and
    deletion behavior.
4.  Implement business logic in services before building screens.
5.  Add authorization: active pub membership, role, object ownership and
    approval separation.
6.  Add tests for success, failure, permissions, duplicates, cross-pub
    access and edge cases.
7.  Review generated migrations.
8.  Run focused tests and checks.
9.  Run the full test suite.
10. Update this README with changes, migration numbers, tests run,
    limitations and next checkpoint.

For technical instructions, identify the correct environment:

-   **PowerShell:** `python manage.py`, `pip`, `cd`, etc.
-   **Django shell:** Python code after `python manage.py shell`.
-   **PostgreSQL `psql`:** SQL commands at the PostgreSQL prompt.
-   **PyCharm editor:** source-code changes to `.py`, `.html`, `.js`,
    `.css` and configuration files.

Do not paste Python source into PowerShell or SQL into the Django shell.

## 12. Business information still to collect

Confirm these with the owner before the relevant stages:

-   Verified product list, categories and active/inactive products.
-   Purchase unit, purchase cost, selling units and conversion factors
    for every product.
-   Selling prices and who may change them.
-   Physical opening stock, including partial/open bottles.
-   Supplier list and contact details.
-   Receipt identity details and applicable Cameroon fiscal/tax
    requirements.
-   Printer requirements: local/Bluetooth printer, PDF sharing or both.
-   Mobile-money confirmation process and available transaction
    references.
-   Credit eligibility, customer limits, due dates and repayment
    permissions.
-   Expense categories and approval thresholds.
-   Opening cash float and exact closing procedure.
-   Business-day closing time and treatment of overnight operations.
-   Devices, browsers, printers and network conditions at the pub.
-   Which actions must work offline and which must wait for server
    confirmation.

Do not invent prices, opening quantities, tax rates or legal receipt
requirements.

## 13. Definition of done

A feature is not complete merely because its page loads or its model
exists.

A feature is complete only when: - Business rules are agreed. - Model
constraints and service validation are in place. - Pub scoping and role
permissions are tested. - Transactions and concurrency are considered. -
Duplicate requests are safe where retries are possible. - Audit and
correction behavior are defined. - Automated tests pass on PostgreSQL. -
The UI works on intended devices and in French. - Error and offline
behavior are understandable. - Documentation and the roadmap are
updated.

## 14. Immediate next actions

1.  Enter the real products, prices, suppliers and opening stock, then
    run a first real count (section 12 lists what is still to collect).
2.  Decide how product photos are served in production (for example
    WhiteNoise or object storage).
3.  Offline queue for the sales screen only, relying on idempotency keys.
4.  Security review, backups and production deployment.
5.  Keep committing after each tested step; run the full test suite
    (about an hour on a laptop) and `makemigrations --check` first.

**Screens only call the existing services and never contain business rules.**

------------------------------------------------------------------------

*Last updated: 2026-12-18 (Stage 19). This document reflects the latest project
context available in the development conversation. Verify actual source
files, migration state and test results before treating any checklist
item as currently complete.*


## Stages 19b–25 — catalogue clean-up, themes and 2026 interface

Full test suite after Stage 23: **763 tests, OK (1 skipped)** on PostgreSQL.
Stages 24 and 25 change templates and CSS only (no new tests, no migration;
the `web` suite of 265 tests passes).

| Stage | What it adds | Migration |
|-------|--------------|-----------|
| 19b | Owner-only deletion of products with no history (sales, deliveries, counts, incidents). "Nettoyer le catalogue" screen with bulk delete. Stock shortcut buttons on the product page. Audit event `product.deleted`. | none |
| 20 | **Apparence**: each pub picks a theme (*Hybride* or *Marché*) and a mode (clair, sombre, auto) under Réglages. `Pub.theme`, `core.setup_services.set_theme` (owner only, audit `pub.theme_changed`). Self-hosted fonts (Fraunces, DM Sans, Manrope). A pub's own brand colours still override the theme accent and menu. | `core.0008_pub_theme` |
| 21 | Dark/light toggle beside the notification bell on every page and on login. New icon set and floating sidebar. New login page. The **owner can delete an open note that already has payments**: payments are refunded, a reason is required, the action is audited and owners are notified (managers are still refused). | none |
| 22 | Sales screen tiles show stock left ("Plus que N", "Épuisé"); receipt-style bill, stepper and category pills. | none |
| 23 | Owner dashboard: "Ventes par heure" chart, to-do links (counts waiting for validation, open incidents), larger KPI hero. Thousands separator changed to U+00A0 because the bundled fonts have no U+202F glyph. | none |
| 24 | Restyled product list, categories and stock pages: search pill, price column, coloured stock-state pills, stock KPI cards. | none |
| 25 | Restyled product page and the form screens (deliveries, counts, incidents, losses): two-column forms, soft rounded fields, tile checkboxes. | none |

### Theming rules (for future screens)

-   Theme tokens live in `web/static/web/themes.css`, loaded after `app.css`.
    The page root carries `data-theme` (`hybride` or `marche`) and `data-mode`
    (`light` or `dark`; absent means automatic). Use the variables
    (`--gold`, `--wine`, `--ink`, `--surface`, `--line`, `--ok`, `--bad`, …),
    never hard-coded colours.
-   Pubs with custom brand colours get `html.brand-custom[data-theme]`
    overrides emitted by the `brand_style` template tag.
-   After a front-end update, hard refresh with Ctrl+Shift+R.
-   Amounts go through the `fcfa` filter; do not format money by hand.

### Behaviour worth knowing

-   Only the owner can delete products (when unused) and delete paid open notes.
-   Deleting a product is refused as soon as it has any history; deactivate it
    instead.
-   Switching theme or mode never changes data; it is stored per pub (theme)
    and per browser (mode).

### Still open

-   Quantity badge on sales tiles is not live-updated (only the bill panel swaps).
-   Offline queue for the sales screen; security, backups and deployment;
    product photo serving in production.
-   Gross margin on the dashboard only once purchase-cost data is reliable.
-   Some service error messages are still in English; no public sign-up;
    `allow_negative_stock` is not enforced; no supplier-debt tracking.
    
    
Date of today is 1/1/2026