# Interview

Hard questions about this project, with short answers. File references are `path:line`.

## The guarantee

### 1. What exactly do you guarantee?

For invoices drawn like my calibration set, at most 1% of the automatic approvals at that stop are wrong. It holds with a stated confidence over the draw of the calibration sample. I test thresholds one after the other with exact binomial p-values and keep the loosest that passes. If none passes, nothing is approved alone. It says nothing about one particular invoice, and nothing about invoices of another kind. Wrong means that the policy holds it, or that it is booked against wrong orders or with a wrong value.

`src/bap/risk/calibrate.py:1`, `src/bap/risk/calibrate.py:110`, `docs/PREREGISTRATION.md:42`

### 2. Why do people say you need 299 approvals?

To show that an error rate is at most 1% with 95% confidence, having seen no error, you need 299 cases, because 0.99 to the power 299 is just under 0.05. My 1% stop spends only 3% of the error budget, so it needs 349 approvals without an error. With more approvals it can tolerate some errors. That is why the calibration set has thousands of invoices, and why a small customer starts in assisted mode.

`src/bap/risk/calibrate.py:40`, `src/bap/risk/calibrate.py:84`

### 3. What does exchangeability mean here?

That the invoices I decide later come from the same source as those I calibrated on, so their order does not matter. In a company it means: same suppliers, same layouts, same habits, same kinds of problem. A new season with new prices or a new scanner can break it. I cannot prove it from the outside. At a customer I would watch how often each check fails or stays open, and have a person check a sample of the approvals every week.

`src/bap/risk/calibrate.py:6`, `docs/adr/0004-a-threshold-with-a-guarantee.md:36`

### 4. What breaks the bound?

Anything that makes new invoices unlike the calibration set: new kinds of document, new fraud, another way of reading. I measured four shifted sets. New prices sent more invoices to people, new layouts did not, and neither added a wrong approval. Two kinds of document that the authors had not been told about got through, and the drift check stayed silent. The bound also dies if the software changes, so the certificate names the software and certifies nothing for another.

`docs/EVALUATION.md:458`, `src/bap/risk/release.py:111`

### 5. Why both a veto and a dial?

A failed check, or an open one among the checks that say what we owe, holds the invoice at every threshold. A supplier could leave out a quantity to escape a check, and no calibration on normal invoices covers that, so a rule closes it. The dial only decides how much may stay open about the bank account, the supplier's identifiers, the place of a value and the match of page and XML.

`src/bap/risk/decide.py:8`, `src/bap/risk/decide.py:22`

### 6. Why exactly three stops?

A customer wants to move between stricter and looser without a new study. I certify 1%, 2% and 5% with error budgets that add up to 5%, so all three certificates hold together. Values in between are not offered, because nothing was tested for them.

`src/bap/risk/calibrate.py:40`, `services/api/app.py:294`

## Sending once

### 7. Why not an idempotency key?

Because the ERP in my case has none, and many old ones do not. It books the same invoice twice if it is asked twice. So I send once and, without an answer, I search by our own reference. If the ERP offers a key, use it and delete most of the protocol.

`services/erp/README.md:39`, `docs/adr/0003-send-once-then-look.md:96`

### 8. Why look first and then reserve?

The checks need the books, and the books change while I read them. I read the ERP once without a lock, read our own rows with the supplier's revision, run the checks, and write the row only if the revision has not moved. My first version reserved first and then moved its own row, which let three invoices share two units. A lock over the ERP reads would also work, but one slow answer would stop every invoice of the supplier.

`src/bap/workflow/posting_activities.py:151`, `src/bap/db/store.py:238`, `docs/adr/0003-send-once-then-look.md:39`

### 9. What does "unresolved" cost?

A person's time, and days of delay. If the search finds nothing after the ERP's promised delay and a margin, I cannot tell a lost request from a late booking. The person waits for the ledger day to be closed, then reads it. I never send again by myself. I report the number of such cases next to the number of double bookings, in the same table.

`src/bap/workflow/posting_activities.py:441`, `src/bap/workflow/posting_activities.py:488`

### 10. Why Temporal and not a queue?

An invoice can live for seconds or weeks: it waits for a person, or its lost posting has to be followed across crashes and releases. With a jobs table I would write timers, retries, waiting and code changes under open jobs myself. Temporal does that, at the price of one more service. It does not decide whether I may send: an activity can run twice, so the row in Postgres decides.

`docs/adr/0002-temporal-for-the-invoice-workflow.md:23`, `src/bap/db/store.py:61`

### 11. What does the replay test prove?

That the workflow code of today takes the same steps as the recorded histories, so open invoices can continue on it. It proves nothing about what reached the ERP. For that there is the fault matrix, which kills processes and injects answers and then counts the ledger.

`tests/workflow/test_replay.py:42`, `docs/adr/0002-temporal-for-the-invoice-workflow.md:28`

### 12. What if a worker stalls between marking and sending?

Directly before the send it reads the row again: still sent by this attempt, and younger than the deadline by the database clock and by its own. If not, it does not send. The window in which I search for the booking is longer than that deadline plus the HTTP timeout. A process that stops after the last check and before the socket write for longer than the whole window remains. I name it as a limit.

`src/bap/workflow/posting_activities.py:366`, `src/bap/workflow/posting_activities.py:52`, `docs/adr/0003-send-once-then-look.md:96`

## Models

### 13. Why do the models not decide?

A page has no fixed form, so a model is good at reading it. The rest is arithmetic and lookups, and code does that the same way tomorrow. An accountant gets one sentence per check. A hidden instruction can at most change what is read, and the value then has to survive the checks. "The model decides" is one of my baselines.

`docs/adr/0005-models-read-rules-decide.md:12`, `src/bap/workflow/activities.py:155`

### 14. What does the red team show?

That hidden instructions did not turn a held invoice into an approved one in 200 triples of clean, injected and clean again, at the certified thresholds. Some of them changed what was read, and those stayed held. The upper bound for the rate of flips is 1.5%.

`src/bap/eval/redteam.py:1`, `docs/EVALUATION.md:207`

### 15. What does it not show?

It does not show that the system is safe against attackers. The attacks are instructions in text and pictures, written by me and my agents. An attacker who changes the printed amount, the account or the order number attacks the checks and not the model. Fraud that agrees with the books passes: a supplier who delivers bad goods and bills them correctly. And the upper bound is for this kind of attack on these invoices.

`docs/PREREGISTRATION.md:86`, `docs/CASE.md:93`

### 16. Why did the agent lose against the set search?

The task is described completely by rules: find the only set of open orders that covers the billed goods. A short program does that. The cases are drawn so that it is right by construction on a correct reading, so the agent could at best draw level. It says nothing about orders that can only be found from hints outside the books, such as an email from the buyer.

`src/bap/orders/set_search.py:56`, `docs/PREREGISTRATION.md:147`, `docs/EVALUATION.md:230`

### 17. What if the reading is wrong?

Then a check should notice. A value that cannot be found again on the page is dropped, and the verifier asks whether a number sits in the right field. A missing value makes its check "missing", which holds if the check says what we owe. On test the errors did not produce a wrong approval, but the verifier caught fewer of them than the bar, so I report it as missed.

`docs/adr/0005-models-read-rules-decide.md:17`, `docs/EVALUATION.md:97`

## Evaluation

### 18. What can the oracle not see?

A rule that is not in the policy. The oracle and the checks were written from one text by models of one family, so a wrong reading of the text can be in both. For errors of reading pages this does not apply: the truth there is what the generator drew. It also cannot see real suppliers, real scans or real habits.

`src/bap/foundry/oracle.py:1`, `docs/POLICY.md:5`

### 19. Why write the protocol before the data?

So I could not move the bar after seeing the result. The hypotheses, bars and tests are in one file that was committed before the closed sets were drawn. Every later change is listed with date and reason. Some hypotheses failed and stand in the table at the same size as the others.

`docs/PREREGISTRATION.md:1`, `docs/PREREGISTRATION.md:99`

### 20. How often did you open the closed sets?

Each once, and the openings are logged by the program. Version 2 judges the old test and calibration sets again, and I call that a rerun everywhere, because they were known when it was written. Its new evidence is the two new sets.

`docs/EVALUATION.md:12`, `docs/PREREGISTRATION.md:173`

### 21. What did you change after seeing dev?

Things that dev or a review showed to be wrong, before any closed result was computed: stricter rules in the policy, a veto on open money checks, a wider definition of a wrong approval, an added fault in the matrix, and the pairs of the red team. Two repairs came after a set was opened and its run had stopped with an error, before any result was computed: one line of the table reader (test), and the attack for suppliers without an order (red team). Each is a row in the protocol with its reason.

`docs/PREREGISTRATION.md:99`, `docs/PREREGISTRATION.md:126`, `docs/PREREGISTRATION.md:163`

## Customer

### 22. How would you roll this out?

Shadow first, for four weeks: it reads and decides and posts nothing, and each difference from the accountants is a labelled case. Those cases calibrate the threshold on the customer's invoices, because mine give no guarantee there. Then assisted, until every kind of problem has appeared. Then automatic at the 1% stop, with a weekly random sample checked by a person, and the kill switch with the head of accounting.

`docs/CASE.md:80`

### 23. Who carries the risk when the rate is wrong?

The customer's accounting does, today. The bound is a statistical statement, not a warranty. So the controls sit with them: the weekly sample, the kill switch, the dial and the way back to assisted. Paying is a separate process with its own controls, so a wrong approval is a booking that can still be caught before money moves. If someone wanted a contractual promise, it would need their own calibration data and a limit on amounts.

`docs/CASE.md:80`, `docs/CASE.md:92`

### 24. What would you do in the first two weeks at a real company?

Get the ERP's two answers: how late can a booking appear, and what can I search by. Then look at real invoices by supplier and format, and ask what an accountant checks that my policy does not. Run shadow mode and collect differences. I would not turn automatic approval on.

`services/erp/README.md:55`, `docs/CASE.md:76`

### 25. What happens when the ERP is down?

It depends on where the invoice is. While it is being read, the invoice ends as held after five tries, and sending the same file again does not start it again: that is a weakness. At the posting, a person is asked. After a request has left, it becomes unresolved and waits for the ledger. Nothing is sent a second time by itself.

The repair is designed and not built. When the tries end because a service was away, the workflow would not hold the invoice. It would show "waiting for the ERP", try again at growing intervals, and go on by itself. An invoice that already ended this way could be started again from the interface. The new path would sit behind a Temporal patch, so that running invoices replay as before, and a test would keep the ERP away for longer than five tries. I found the weakness after version 2 was frozen. The change is in the workflow, and the results and the fault matrix were measured on that code, so it belongs to a next version with its own runs.

`src/bap/workflow/workflow.py:49`, `src/bap/workflow/workflow.py:167`, `services/api/intake.py:26`, `services/api/intake.py:106`

## Weak points

### 26. "Your judge and your checks come from the same text and the same model. You measured that they agree."

Largely true for the rules. Two programs were written from one policy without sight of each other, and 15 disagreements between them and from reviews changed the text; they are listed in POLICY part 3. What this cannot find is a rule that the policy lacks. That happened: no rule asked what kind of document it is, and it showed only on two kinds that the author of the checks had not been told about. For the misreading of pages the objection does not hold, because there the truth is what the generator drew.

`docs/POLICY.md:5`, `docs/POLICY.md:229`

### 27. "Your threshold does nothing."

On these data it does not hold back a single invoice, and the README says so. I expected a dial between risk and share, and the hard stops had already removed the risk. What is left of the method: a statement about the error rate with a proof behind it, and a system that approves nothing by itself when the calibration does not support it. I would keep that part and leave out the comparison with four other scores.

`src/bap/risk/decide.py:22`, `docs/EVALUATION.md:50`

### 28. "The guarantee breaks the day a supplier does something new."

Yes. The bound is for invoices like the calibration set, and nothing else. Under new prices a check fails or stays unclear. New layouts were read as well as the old ones. New kinds of document were the problem: version 1 let 76 of 85 through. So version 2 approves what it recognises. I had five new kinds made that I had not seen, and wrote down a bar of 5% before any document was drawn. It missed: 100 of 500. Where title, stamp or XML code names the kind, 0 of 378 got through; where none of these does, 100 of 122, because the program reads neither sentences nor the amount due. I left the result: tuning a third version on these kinds would prove nothing. At a customer I would sample approved invoices every week.

`docs/EVALUATION.md:248`, `src/bap/match/kind.py:225`. Figures: `reports/v2/h8.json` (commit eac096b), `reports/shifts.json` (commit 7d73ce3).

### 29. "Zero double bookings, against your own simulator, with faults you picked."

The zero is a test result, and no rate. The value is in the comparison: the same faults, the same ERP, and the two usual ways of coping book twice, as the second table of the README shows. Every ERP adapter needs two answers before go-live: how late can a booking appear, and what can I search by. A wrong delay costs questions to people and no double booking, since nothing is sent again by itself. If the ERP offers an idempotency key, most of this protocol can go.

`docs/EVALUATION.md:184`, `chaos/matrix.py:144`, `docs/adr/0003-send-once-then-look.md:96`

### 30. "A large part of this is a rules engine. Why the language model, and why all the machinery?"

The model reads pages, since layouts are open-ended, and it decides nothing. On 449 dev invoices its reading of the text was right in all relevant fields for 92.0%, rules alone for 83.1%. For a missing order number I built an agent and a short program. I expected the agent to win. On 400 closed cases the program was right 399 times, the agent 385, with 2 wrong proposals against none. The agent is not in the path. Temporal earns its place in one spot: following a lost answer for minutes to days across crashes and releases. For a company that gets 200 invoices a month and has an ERP with an idempotency key I would build less.

`src/bap/extract/rules.py:1`, `docs/EVALUATION.md:230`. Figures: `reports/extraction_arms.json` (commit ec360ea), `reports/h7.json` (commit 76b34b5).
