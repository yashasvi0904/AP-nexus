# AP Nexus — Workflow, Edge Cases and Decision Rules

## 1. End-to-end pipeline

Each box is a stage the live run view shows with status (`running / passed / warning / failed / skipped`),
duration and key outputs. Red exits stop the pipeline early; the remaining stages are marked `SKIPPED` with the reason.

```mermaid
flowchart TD
    A([Upload: PDF / JPG / PNG<br/>single or bulk]) --> B{1. Ingest<br/>size · signature · integrity<br/>encrypted · blank}
    B -- invalid file --> X0[[Document REJECTED as upload<br/>no invoice record created<br/>EC-8]]
    B -- ok --> B2[Store original · SHA-256 · job ID<br/>split multi-invoice PDFs]
    B2 --> C{2. Quality assessment<br/>text layer? DPI · blur · skew · contrast}
    C --> D[3. Text extraction<br/>native text → OCR raw → OCR enhanced<br/>→ alt engine → LLM vision]
    D --> E{Readable?}
    E -- no, after bounded retries --> P1[[PENDING · request readable copy<br/>EC-1]]
    E -- yes --> F[4. Structuring<br/>LLM JSON or offline parser<br/>grounding + field confidence]
    F --> G{5. Completeness gate<br/>critical fields present &<br/>above confidence threshold?}
    G -- no --> P2[[PENDING · request missing fields<br/>no PO matching attempted · EC-2]]
    G -- not an invoice --> X1[[Document REJECTED as upload<br/>EC-8 unrelated document]]
    G -- yes --> H[6. Vendor verification<br/>GSTIN → master · name · status]
    H --> I[7. GST / HSN-SAC<br/>rate · intra vs inter-state · recompute]
    I --> J[8. Arithmetic<br/>lines · subtotal · tax · total]
    J --> K[9. Duplicate detection<br/>multi-signal score]
    K --> L[10. PO match<br/>explicit / implied · lines · price · cumulative]
    L --> M[11. GRN match<br/>billed vs received, cumulative]
    M --> N[12. Exception memory<br/>retrieve · scope guardrails]
    N --> O{13. Decision engine}
    O --> AP[[APPROVED → payment queue]]
    O --> PE[[PENDING → review task<br/>+ vendor email draft]]
    O --> RE[[REJECTED → blocked, reason, link]]
    PE -. reviewer action .-> R[Human review<br/>correct · approve · reject · request info<br/>save to memory]
    R --> O
```

Note: stages 6–11 all run even if an earlier one finds a problem (unless it is a hard stop), so the reviewer
sees **every** issue at once rather than one per round-trip with the vendor.

Hard stops: invalid file (1), unreadable (3), missing critical fields / not an invoice (5),
confirmed duplicate (9 — later stages skipped so a duplicate never reserves PO balance).

When an invoice stops at the completeness gate, the vendor stage is shown as `skipped` with an **unverified vendor
suggestion** for the reviewer (e.g. "V001 — printed GSTIN differs from the registered one only at position 11: 'I' vs '1'").
It never verifies the vendor and never changes the PENDING outcome.

Probable duplicates: PENDING, PO balance evaluated but **not reserved** (`RESERVATION_DEFERRED`) until a reviewer
confirms it is not a duplicate; the reservation is then attempted transactionally and the invoice awaits the decision.

Multi-invoice PDFs: invoices are processed one after another; each invoice's stages are published live, and a processing
error in one invoice sends only that invoice to PENDING (`PROCESSING_ERROR`) — the job finishes as `completed_with_errors`.

---

### 1a. The LangGraph graphs (generated from the running code by `GET /api/workflow/graph`)

Document graph:

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	quality(quality)
	text_extraction(text_extraction)
	structuring(structuring)
	unreadable(unreadable)
	not_invoice(not_invoice)
	invoices(invoices)
	__end__([<p>__end__</p>]):::last
	__start__ --> quality;
	quality -.-> not_invoice;
	quality -.-> text_extraction;
	quality -.-> unreadable;
	structuring -.-> invoices;
	structuring -.-> not_invoice;
	structuring -.-> unreadable;
	text_extraction -.-> not_invoice;
	text_extraction -.-> structuring;
	text_extraction -.-> unreadable;
	invoices --> __end__;
	not_invoice --> __end__;
	unreadable --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

Invoice graph (run once per invoice found in the file):

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	completeness(completeness)
	vendor(vendor)
	tax(tax)
	arithmetic(arithmetic)
	duplicates(duplicates)
	po_match(po_match)
	grn_match(grn_match)
	exceptions(exceptions)
	decision(decision)
	finalise_stopped(finalise_stopped)
	__end__([<p>__end__</p>]):::last
	__start__ --> completeness;
	arithmetic -.-> duplicates;
	arithmetic -.-> finalise_stopped;
	completeness -.-> finalise_stopped;
	completeness -.-> vendor;
	decision -.-> __end__;
	decision -.-> finalise_stopped;
	duplicates -.-> finalise_stopped;
	duplicates -.-> po_match;
	exceptions -.-> decision;
	exceptions -.-> finalise_stopped;
	grn_match -.-> exceptions;
	grn_match -.-> finalise_stopped;
	po_match -.-> finalise_stopped;
	po_match -.-> grn_match;
	tax -.-> arithmetic;
	tax -.-> finalise_stopped;
	vendor -.-> finalise_stopped;
	vendor -.-> tax;
	finalise_stopped --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## 2. Decision rules (deterministic, evaluated in order)

### 2.1 REJECTED — only on confirmed evidence under explicit policy
| Code | Condition |
|---|---|
| `DUPLICATE_CONFIRMED` | Same vendor + same normalised invoice number already holds a payable record, or identical file hash of a processed invoice |
| `VENDOR_BLOCKED` | Vendor resolved by GSTIN and its master status is `blocked` |
| `GSTIN_INVALID` | GSTIN fails check digit/structure **and** was read from a high-confidence digital text layer |
| `OVERBILLING_POLICY` | Billed beyond PO **and** policy `po.overbilling_action = reject` (default is `pending`) |

### 2.2 PENDING — anything uncertain or needing a human
`UNREADABLE`, `MISSING_CRITICAL_FIELDS`, `LOW_CONFIDENCE`, `VENDOR_UNKNOWN`, `VENDOR_NAME_GSTIN_CONFLICT`,
`GST_VERIFICATION_UNAVAILABLE`, `TAX_MISMATCH`, `ARITHMETIC_MISMATCH`, `DUPLICATE_PROBABLE`, `PO_NOT_FOUND`,
`PO_AMBIGUOUS`, `PRICE_VARIANCE` (not covered by memory), `QTY_OVER_RECEIVED`, `PO_OVERBILLED`,
`BUNDLE_MAPPING_AMBIGUOUS`, `CURRENCY_UNSUPPORTED`, `ABOVE_AUTO_APPROVAL_LIMIT`.

Each PENDING creates a review task stating exactly what is needed and, where the vendor must act, a draft email.

### 2.3 APPROVED — only if all of the following hold
critical fields reliable · vendor active & GSTIN consistent · no duplicate · tax correct within rounding ·
arithmetic correct · PO matched · billed ≤ received (cumulative) · price within tolerance **or** covered by an
eligible memory record · amount ≤ auto-approval limit · no open high-severity check · **every stage actually ran**
(fail closed: a stage that never ran → `PIPELINE_INCOMPLETE`; a crashed stage → `PROCESSING_ERROR` with a review task).

Server restart: running jobs are marked interrupted (re-processable from the run view), queued jobs resume, and any invoice
left mid-pipeline becomes PENDING / PROCESSING_ERROR with its reservations released and a review task opened.

Reviewer actions (approve, reject, request information, correct fields, re-decide, confirm not-duplicate) first *claim*
the PENDING invoice with a conditional update, then re-check every guard on the locked row; a concurrent action gets a
409, never a partial or double outcome. An approval covers only the findings the reviewer saw.

### 2.4 What exception memory may and may not do
| May resolve | May never override |
|---|---|
| `PRICE_VARIANCE` within the recorded ceiling, same vendor + item + currency, inside validity window | confirmed duplicate · vendor failure · GST/tax failure · qty above PO/GRN · expired or revoked records · different item · auto-approval limit |

---

## 3. Edge-case handling flowchart

```mermaid
flowchart LR
    subgraph EC8[EC-8 Invalid file]
        a1[signature ≠ PDF/PNG/JPG] --> a9[Upload rejected + corrective action]
        a2[PDF won't open / truncated] --> a9
        a3[password protected] --> a9
        a4[blank / no content] --> a9
    end
    subgraph EC1[EC-1 Unreadable]
        b1[blur/skew/low DPI] --> b2[enhance + deskew] --> b3[OCR retry, alt engine]
        b3 -- still below quality --> b4[PENDING + 'send readable copy' draft]
    end
    subgraph EC2[EC-2 Missing fields]
        c1[field null] --> c2{absent in text<br/>or OCR failure?}
        c2 -- OCR failure --> c3[treat as unreadable region → PENDING]
        c2 -- absent --> c4[PENDING + request that field]
    end
    subgraph EC3[EC-3 Duplicate]
        d1[hash · vendor · inv no · amount · date · lines] --> d2{score}
        d2 -- confirmed --> d3[REJECTED, linked to original]
        d2 -- probable --> d4[PENDING, side-by-side to reviewer]
    end
    subgraph EC4[EC-4 Split billing]
        e1[lock PO] --> e2[prior allocations + this invoice]
        e2 -- ≤ PO --> e3[reserve allocation]
        e2 -- > PO --> e4[PENDING: excess ₹X, nothing reserved beyond balance]
    end
    subgraph EC5[EC-5 Bundled lines]
        f1[LLM proposes mapping] --> f2[Python checks qty + value]
        f2 -- consistent & unique --> f3[matched]
        f2 -- ambiguous --> f4[PENDING]
    end
    subgraph EC6[EC-6 Recurring price variance]
        g1[price > tolerance] --> g2[memory lookup] --> g3{in scope & valid?}
        g3 -- yes --> g4[resolved, record cited]
        g3 -- no --> g5[PENDING]
    end
    subgraph EC7[EC-7 Tax mismatch]
        h1[HSN rate · state codes] --> h2[recompute] --> h3{diff ≤ rounding?}
        h3 -- no --> h4[PENDING + 'corrected invoice' draft]
    end
```

---

## 4. Demo scenario catalogue (synthetic data)

| # | Scenario | Input | Expected |
|---|---|---|---|
| H1 | Happy path, intra-state | Sahyadri Office Supplies vs PO-2026-0101 (digital PDF) | APPROVED |
| H2 | Happy path, scanned | Same structure, scanned image | APPROVED |
| EC-1 | Unreadable scan | Heavily blurred/noisy image | PENDING (request readable copy) |
| EC-2 | Missing fields | Invoice without invoice no. and PO ref | PENDING (request fields) |
| EC-3a | Confirmed duplicate | H1 re-sent as a scan with a different filename | REJECTED, linked to H1 |
| EC-3b | Probable duplicate | Same vendor/amount/date, different invoice no. | PENDING |
| EC-4 | Split billing over PO | Indus Packaging inv #3 on PO-2026-0501 (₹40k + ₹35k + ₹40k vs ₹1,00,000) | PENDING, ₹15,000 excess |
| EC-5 | Bundled lines | Deccan IT "IT Equipment Package" vs 3-line PO-2026-0302 | APPROVED if mapping verifies, else PENDING |
| EC-6a | Recurring price variance | Vindhya HPK-200 @ ₹10,500 vs PO ₹10,000, prior approval CA-2026-014 | APPROVED via memory (cited) |
| EC-6b | Variance beyond memory scope | Same item @ ₹10,800 | PENDING |
| EC-7 | GST mismatch | Sahyadri (KA→KA) invoice charging IGST | PENDING |
| EC-8 | Invalid file | Corrupted PDF / password PDF / renamed .docx | Upload rejected with reason |
| X1 | Blocked vendor | Ganga Electricals | REJECTED |
| X2 | Partial delivery | Deccan IT printers: billed 4, received 2 | PENDING (await GRN) |
