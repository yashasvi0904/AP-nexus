# ERP master-data synchronization design

**Status: design only.** As of 2026-12-03 this application has no live ERP connector, SAP endpoint, credentials, or scheduled sync. The CSV import remains the working master-data path. Do not configure production credentials or imply that SAP data is currently synchronized.

## Connector architecture

Keep ERP-specific protocol and field handling outside the invoice workflow:

1. **Product adapter:** one adapter per confirmed SAP product and deployment (for example S/4HANA Cloud, S/4HANA on-premise, ECC, or Business One). It owns authentication, API/service selection, paging, rate limits, and source-specific response parsing. It must not write AP Nexus tables directly.
2. **Canonical records:** adapters map source records to vendor, PO header/line, and goods-receipt/header/line fields. Reject or quarantine incomplete and ambiguous records; never invent identifiers, quantities, or receipt acceptance.
3. **Shared master-data writer:** factor validation and persistence into a shared service used by both CSV and ERP imports. Preserve CSV as a fallback and run both sources through the same duplicate, GSTIN/state, PO/vendor, line, and receipt/PO checks.
4. **Sync coordinator:** separate from adapters. It owns scheduling, per-source cursors, idempotency, retries/backoff, audit events, and operator-visible run results. The requested scheduled polling is a future capability, not active behavior.
5. **Source identity:** before sync is implemented, add durable source-system and external-ID metadata for vendors, POs, PO lines, GRNs, and receipt lines, plus a cursor/run ledger. Keys must include SAP system/client and company-code or purchasing-organization scope where applicable. Do not use display codes alone as global IDs.

ERP sync must not approve invoices or create payment instructions. Newly synchronized records only become matching data; invoice validation and the three-way match still run through the existing pipeline. Changes to master data must be auditable and existing invoices must be explicitly reprocessed (or re-evaluated by a future, separately designed workflow).

## SAP product requirements

The exact APIs and authentication mechanism cannot be selected until the customer's product, release, tenant, and SAP configuration are known. SAP API names and URLs must be taken from the customer's release-specific API catalog or API specification; this design intentionally does not prescribe endpoint paths.

| Product/deployment | Required API capabilities | Authentication and prerequisites to confirm |
|---|---|---|
| **SAP S/4HANA Cloud, public edition** | Released read APIs for supplier/business-partner master, purchase-order headers and items, and goods-receipt/material-document quantities linked to PO items. Select APIs from the Business Accelerator Hub for the customer's edition/release. | Tenant and release; communication scenario/arrangement and communication system/user required by each selected API; the API's documented inbound auth flow and scopes/roles; TLS and outbound reachability from the AP Nexus backend; sandbox/test tenant. Do not assume one auth method applies to every API. |
| **SAP S/4HANA, private cloud or on-premise** | Release-compatible, activated APIs or an approved integration layer exposing the same three data domains. Confirm the installed release and whether the customer exposes released OData services, APIs through SAP Integration Suite, or another approved gateway. | System/client, Gateway or integration-layer configuration, service account and least-privilege read authorizations, the configured auth method, certificates/TLS, VPN/private routing if required, and a non-production system. Do not assume public-cloud API availability or identical service versions. |
| **SAP ECC** | Customer-confirmed read interface for supplier master, PO headers/items, and goods receipts. This may be an existing Gateway service or an approved middleware/API façade over supported ECC interfaces. A REST interface is not assumed to exist. | ECC release and installed components; exact service/API specification from the SAP Basis/integration team; approved middleware if the source is RFC/BAPI rather than HTTP; read-only service identity; network route, certificates, and test environment. Do not reuse S/4HANA service names without verification. |
| **SAP Business One** | Version-supported Service Layer resources for business partners, purchase orders, and goods-receipt POs, verified against the installed version's official reference. | Business One version and deployment; Service Layer availability/configuration; supported auth/session mechanism for that version; company database, read permissions, TLS, network access, and a test company. Do not assume the same resources or auth behavior across versions. |

### Common field mapping

| AP Nexus record | Required source data | Mapping notes |
|---|---|---|
| Vendor | Stable external ID, vendor code, legal name, GSTIN (if registered), state code, status; optional trade name, address, email, currency, payment terms | Scope identity by SAP system/client and organizational scope. Validate GSTIN format/state; SAP presence alone is not proof of GST registration validity. Bank details are not needed for invoice matching and should not be synchronized by default. |
| Purchase order | Stable external ID, PO number, vendor external ID, PO date/status/currency, taxable total, place of supply, payment terms, and stable line IDs | Resolve vendor references using source IDs, not fuzzy names. Map each line's number/ID, description, item code, HSN/SAC, quantity, UOM, unit price, and GST rate. Confirm currency and amount semantics against the source. |
| Goods receipt | Stable external ID, GRN/material-document number, PO external ID, receipt date/status, and receipt-line references | Map each received line to its PO line and preserve received and accepted quantities separately. Never infer receipt from an invoice, PO, or delivery note that is not an authoritative receipt record. |

## Go-live checklist

The SAP owner and AP Nexus operator must provide/confirm all of the following before a connector is built:

- Product, deployment type, release/version, tenant/system/client, and relevant company-code/purchasing-organization scope.
- Official API catalog entries and versioned API specification/OData metadata for all three data domains, including pagination, delta/filter support, rate limits, and deletion/change semantics.
- Approved authentication flow and least-privilege read-only service account; secret storage and rotation owned by deployment operations. Credentials must never be placed in browser code, CSV files, source control, or chat.
- A network path from the backend (public HTTPS, private network/VPN, or approved gateway) and a non-production SAP environment with representative data.
- Confirmed field mapping, stable source keys, currency/amount conventions, GST/state handling, status semantics, and how PO amendments and reversals should be represented.
- Agreed poll cadence, acceptable sync lag, failure alerts/retry policy, audit retention, and a reconciliation process for rejected records.

Until that checklist is satisfied, administrators should continue using **Settings → Master-data import**. CSV import remains supported whether or not a future ERP connector is available.

## Official starting points

- [SAP Business Accelerator Hub](https://api.sap.com/) — discover APIs and integrations; filter and verify against the exact product/release.
- [SAP Help Portal: S/4HANA Cloud API documentation search](https://help.sap.com/docs?q=S%2F4HANA%20Cloud%20API%20communication%20arrangement)
- [SAP Help Portal: S/4HANA on-premise API documentation search](https://help.sap.com/docs?q=S%2F4HANA%20on-premise%20OData%20API)
- [SAP Help Portal: ECC Gateway/API documentation search](https://help.sap.com/docs?q=SAP%20ECC%20Gateway%20OData%20API)
- [SAP Help Portal: Business One Service Layer documentation search](https://help.sap.com/docs?q=SAP%20Business%20One%20Service%20Layer%20API)

These are discovery references, not confirmation that a particular API is enabled or suitable in a customer's SAP system. Confirm exact services, versions, auth, and permissions with the customer's SAP administrator.
