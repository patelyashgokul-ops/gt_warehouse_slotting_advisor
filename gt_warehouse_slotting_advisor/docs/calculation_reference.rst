Calculation reference
======================

A physical pick event is one completed picking, one product variant and one exact
source bin, using the policy's explicitly selected physical collection operations.
Split move lines and lots do not multiply that event. Units moved remain a separate
UoM-normalized measure. Products without reliable history are Unclassified.

ABC uses descending physical-event counts with deterministic product identity ties.
A product belongs to the class whose cumulative threshold it started below:
A below 80%, B below 95%, C thereafter, using the configured thresholds.

Physical utilization = physical occupied volume / known bin volume capacity.
Projected utilization = (physical occupied volume + pending inbound volume +
additional distinct approved commitment volume) / known capacity. A linked advisor
transfer and its commitment are one obligation. Expected outbound stock does not
free physical space before actual departure. Unknown inputs yield unavailable
capacity; they do not mean zero stock or unlimited capacity.

For capacity 2.00 m3, physical volume 1.20 m3, pending inbound 0.30 m3 and a distinct
commitment of 0.20 m3, physical utilization is 60% and projected utilization is 85%.
Capacity estimates do not guarantee geometric packing or structural rack safety.

Financial estimates
-------------------
Daily events = reliable physical events / analysis working days.
Seconds saved per event = source estimated access seconds - destination estimated
access seconds. Daily hours saved = daily events x seconds saved / 3600.
Projected hours saved = daily hours saved x projection working days.
Projected labor value = projected hours saved x hourly labor cost.
Relocation labor cost = relocation minutes / 60 x hourly labor cost.
Total relocation cost = relocation labor cost + additional expense.
Net projected benefit = projected labor value - total relocation cost.
Daily labor value = daily hours saved x hourly labor cost.
Payback working days = total relocation cost / positive daily labor value.
ROI percentage = net projected benefit / positive relocation cost x 100.
Zero/negative denominators have unavailable ROI/payback, not fabricated percentages.
Currency rounding is for display and company-currency totals; eligibility uses
unrounded values. Financial assumptions and raw results are preserved historically.

USB Cable example: 120 events/day, 35 to 15 estimated seconds/event, USD 10/hour,
26 projection working days, 90 relocation minutes and USD 5 additional expense:
20 seconds/event saved; 40 minutes/day; 17.333333 projected hours;
USD 173.33 projected labor value; USD 15 labor cost; USD 20 total cost;
USD 153.33 net projected benefit; USD 6.666667 daily value; 3 working days payback;
766.67% ROI. These are estimates, not guaranteed cash savings or accounting profit.

Only selected destinations enter plan totals. Alternatives do not each count as a
separate benefit. Do not add individual ROI percentages or payback days. Portfolio
payback divides compatible selected relocation costs by daily estimated labor value.
Do not combine different company currencies or incompatible projection periods.
No accounting entries are created.
