# Attendance sensitivity in a hypothetical case

This example uses the existing placeholder **Example Official** scenario from
[One hypothetical case](single-case.md). It changes only an assumption in the
arithmetic model. It does not describe a real vote or any real person's behavior.

--8<-- "examples/generated/flips-absence.md"

The `--allow-absence` option enables the model to consider attendance in addition
to stance changes. The value `--absence-cost 0.3` is a hypothetical objective
weight relative to a stance change, not a probability of absence, a monetary cost,
or a measured effect. The result depends on the supplied inputs and the voting
rules for the selected gate.

The output labels absences as **procedural sensitivity, not a recommendation**.
This is a comparison of model assumptions, not a prediction or a suggestion
that anyone should be absent. See [Responsible use](../responsible-use.md) and
[Validation and limits](../methodology/validation.md).
