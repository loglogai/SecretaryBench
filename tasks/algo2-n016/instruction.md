Follow the instructions below exactly.

"Emit" means: write that item as plain text in your reply, on its own line. Write nothing else at any point: no labels, no commentary, no formatting.

perform this sequence for 16 iterations in this exact order:
   * call the `draw` tool; it returns a number
   * from the 2nd iteration on, if the number is larger than the number drawn in the previous iteration, call the `tick` tool (an equal number is not larger)
   * if the number is even emit A
   * if the number is divisible by 3 emit B
   * if the two emit rules above emitted nothing in this iteration, call the `tick` tool
   * emit the number of As multiplied by the number of Bs emitted so far, plus the number of `tick` calls made so far (every count includes this iteration)
