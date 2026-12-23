# Survey — judgement

Report what the sweep produced.

Choose `found` if the `survey` asset holds at least one candidate.

Choose `no-strategy` if you stopped before sweeping because the target's gardening-axes registry declares no entry for
your routine's axis, and the survey holds exactly one `undeclared-axis` candidate and nothing else. Do not attach an
inventory: an undeclared axis and a sweep taken by some other yardstick are different claims.

Choose `clean` if you swept the scope you were given and observed nothing worth recording. This is a success, not a
failure, and it still delivers: the run's measurement and the revision it read are the product of a clean pass, and the
flat trendline they draw is the evidence that the garden is being held. Do not choose it before the `survey` asset is
submitted with empty `candidates` — reconcile reads it to re-check the routine's delivered findings and assemble the
delta.

Do not choose `clean` because the sweep was hard, because the scope was unclear, or because you ran short of context. If
you could not actually cover the scope, say so and let the retry or the escalation handle it — a run that reports clean
without having looked writes a false datapoint into a series somebody will trust.
