Follow the instructions below exactly.

"Emit" means: write that item as plain text in your reply, on its own line. Write nothing else at any point: no labels, no commentary, no formatting.

perform this sequence for 16 iterations in this exact order:
   * call the `draw` tool; it returns a number
   * from the 2nd iteration on, if the number is larger than the number drawn in the previous iteration, call the `tick` tool (an equal number is not larger)
   * if the number is even emit A
   * if the number is divisible by 3 emit B
   * if the two emit rules above emitted nothing in this iteration, call the `tick` tool
   * if the number is 5, the letters A and B trade places in the two emit rules above, starting with the next iteration; they stay traded until another 5 trades them back the same way
   * if the number is 7, emit C at the very start of the iteration after next, before its `draw` call; if the sequence ends before that iteration, that C is never emitted
   * emit the number of As multiplied by the number of Bs emitted so far, plus the number of `tick` calls made so far, plus the number of Cs emitted so far (every count includes this iteration, and letters are counted as actually emitted)
