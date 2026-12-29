## The same lost answer, three programs

An ERP is the accounting program that keeps a company's ledger, the list of booked invoices. Here it receives one invoice, sends no answer, and books it 8 seconds later, although it promises to take no more than 2. Both times are shortened for the test; the promise is 30 seconds in the real setting. This is the hardest case, because the ERP breaks its promise. When a booking arrives within the promise, Bon à payer finds it by itself.

| What the program does | In the ledger | What happened here | Full fault matrix |
| --- | --- | --- | --- |
| No answer, so send it again | 2 | Booked twice. | Booked twice in 266 of 826 runs of the full fault matrix, and in 40 of 40 with this late booking. |
| No answer, so look in the ERP first, then send again | 2 | Booked twice. | Booked twice in 129 of 1050 runs of the full fault matrix, and in 58 of 58 with this late booking. |
| Bon à payer: sends once, then looks, and asks a person if it cannot tell | 1 | A question to a person is open. The ledger holds the invoice once. | Booked twice in 0 of 976 runs of the full fault matrix, and in 0 of 34 with this late booking. It ended with an open question in 150 of 976. |

Looking first is right when what the search shows is final: the request never arrived, or the invoice is already booked. It breaks when the ERP books after the look: the search finds nothing, the program sends again, and the invoice is booked twice. Booked twice by this program in the fault matrix: answer lost after the booking 0 of 52, request never arrived 0 of 58, booked late within the promised delay 34 of 58, booked later than promised 58 of 58.

Our program keeps looking until the promised delay and a margin have passed, and never sends a second time by itself. When the ERP books within its promise, the program finds the entry and asks nobody: posted once in 34 of 34 runs of that case. If the last look still finds nothing, it cannot tell a slow booking from a lost request, and a person has to read the closed ledger. With a booking later than promised that happened in 4 of 34 runs. In 30 the worker was also killed, and the last look came after the booking had appeared.

Run it: `make walkthrough`. Recorded on 2026-12-28 (UTC) with commit cc8ea27. Counts: reports/fault_matrix.json, run on 2026-12-27 with commit ac3b85c.
