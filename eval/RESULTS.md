# Evaluation results

Run 2026-12-16 17:12 UTC against `http://localhost:8077` with `python eval/run_eval.py`. **16 of 16 passed**, 0 failed, 0 skipped.

| Check | Input | Expected | Observed | Result | Note |
|---|---|---|---|---|---|
| 1. Steel invoice | 01_steel_tax_invoice.pdf | 30 rows, total 112406.80, totals reconcile | 30 rows, total 112406.80, ok | pass |  |
| 2. Timber scan (OCR) | 02_timber_handwritten_scan.pdf | 24 rows, seller GSTIN 05DEMOX0205T1ZX, mismatch of 75.00, handwritten note kept | 24 rows, GSTIN 05DEMOX0205T1ZX, mismatch 75.00, note kept | pass |  |
| 3. PNG invoice | 03_scanned_invoice.png | total 3250.00, difference 10.00, scribble flagged not transcribed | total 3250.00, difference 10.00, 1 flagged region(s) | pass |  |
| 4. GST register | 04_GST_sectionwise_invoice_register.pdf | 173 rows, credit rows negative | 173 rows, 21 credit rows, all negative: True | pass |  |
| 5. Single rotated page of a 2-page invoice | timber_invoice_handwritten_rotated.jpg | total missing (not 0), missing_pages warning | total None, rotation 90, warnings ['illegible_region', 'low_confidence', 'missing_field', 'missing_pages'] | pass |  |
| 6. Cedar deadline across documents | Cedar: claim deadline question | 14 calendar days (agreement p.13) overrides the 30-day standard; the notice states none | The claim (remedy request) deadline for a delayed temperature‑controlled shipment is 14 calendar days after the scheduled delivery date. The vendor agreement also contains a general operative requirement of 30 calendar days, but Schedule C 13.2 explicitly overrides that standard for temperature‑cont | pass |  |
| 7. Three suppliers, each from its own bill | Juniper: who supplied steel, timber, shoes | Northforge (steel), Cedarline (timber), Dockstep (shoes), each cited to its own invoice | The steel stock was supplied by Northforge Steelworks. Northforge Steelworks has GSTIN 05DEMOX0441J1ZX. The timber was supplied by Cedarline Timber Company. Cedarline Timber Company has GSTIN 05DEMOX0205T1ZX. The safety shoes were supplied by Dockstep Industrial Footwear. Dockstep Industrial Footwea | pass |  |
| 8. Seller vs manufacturer vs registrant | Meridian: steel supplier, maker, maker's GSTIN | Rivetlane sold, Arcbeam made, GSTIN 05DEMOX0105A1ZX from the registration (not the seller's) | The supplier (seller) of the steel is Rivetlane Metals Distribution. The manufacturer of the steel is Arcbeam Rolling Works. The GSTIN belonging to the manufacturer Arcbeam Rolling Works is 05DEMOX0105A1ZX. | pass |  |
| 9. Conflicting GSTINs | Meridian: GSTIN of Orchard Span Hire | reports a conflict: several GSTINs are printed for this name | Orchard Span Hire is shown with multiple GSTINs in the register: 05DEMOX0831D1ZX, 05DEMOX0838D1ZX, 05DEMOX0845D1ZX, 05DEMOX0852D1ZX, 05DEMOX0859D1ZX, 05DEMOX0866D1ZX, 05DEMOX0873D1ZX, 05DEMOX0880D1ZX, and also listed as Unregistered. | pass | 8 different GSTINs in evidence.  |
| 10. Honest 'not found' | Cedar: late payment interest; Juniper: Lockstep's GSTIN | Not found for both (no invented rate or GSTIN) | not_found / not_found: GSTIN of Lockstep Footwear Works not found in the provided evidence. | pass | Lockstep is named only as manufacturer; just the seller Dockstep has a GSTIN printed. |
| 11. Same file twice | 01_steel_tax_invoice.pdf uploaded again | same document id, nothing new indexed | duplicate=True, same id=True, 3 documents | pass |  |
| 12. Damaged PDF beside a good one | corrupted_invoice_expected_failure.pdf + 01_text_invoice.pdf in one upload | damaged one failed at extract without retries; the other ready | failed at extract (unreadable_pdf, attempts 1); other ready | pass |  |
| 13. Temporary fault while indexing | timber_invoice_handwritten_page.png with a simulated index fault | ready on the second index attempt; OCR ran once | ready; events ['uploaded', 'started', 'extracted', 'retry_scheduled', 'started', 'ready'] | pass |  |
| 14. Answer reuse | same question twice, after a duplicate upload, after a new document | fresh -> reused -> reused -> fresh | fresh -> reused -> reused -> fresh (index 4 -> 5) | pass |  |
| 15. Isolation | Juniper URLs opened by an unassigned colleague and by another firm | 404 for every request | status codes [404, 404, 404, 404, 404, 404] | pass |  |
| 16. Query during another firm's upload | other firm uploads a 2-page scan; Juniper asks the timber GSTIN | answer with 05DEMOX0205T1ZX while the other firm's file is still queued or processing | GSTIN found: True; other firm's file was processing when the answer came back | pass |  |

## Notes

- **Reuse (check 14).** A written answer is stored under a key made of the firm, the client workspace, the question, the document filter, the last two turns, the workspace's index version and the retrieval, prompt and model versions. A new ready document raises the index version in the same transaction that makes it searchable, so the next ask misses the old entry and is computed fresh. A duplicate upload changes nothing, so reuse is correct. Entries live 24 hours, at most 200 per workspace; evidence-only answers are never stored.
- **Limitation to address next.** Extraction is rule-based: an invoice whose layout the rules do not recognise comes back with missing fields (null), not wrong ones. The next step is a language-model fallback for missing fields only, checked against the page text the same way answers are.

