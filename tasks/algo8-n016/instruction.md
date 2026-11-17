Follow the instructions below exactly.

"Emit" means: write that item as plain text in your reply, on its own line. Write nothing else at any point: no labels, no commentary, no formatting.

perform this sequence for 16 iterations in this exact order:
   * from the 2nd iteration on, if the last number you emitted in the previous iteration is even, call the `tick` tool
   * call the `draw` tool; it returns a number
   * keep a running value V, which starts at 0: if the number is odd add it to V; if it is even subtract it from V, and if that would make V negative set V to 0; in an iteration where A and B are traded (see below) it is the other way round: add an even number, subtract an odd one, and again never go below 0
   * from the 2nd iteration on, if the number is larger than the number drawn in the previous iteration, call the `tick` tool (an equal number is not larger)
   * if the number is even emit A
   * if V is now 10 or more, call the `tick` tool and subtract 10 from V
   * if the number is divisible by 3 emit B
   * if the two emit rules above emitted nothing in this iteration, call the `tick` tool
   * if the number is 5, the letters A and B trade places in the two emit rules above, starting with the next iteration; they stay traded until another 5 trades them back the same way
   * if the number is 7, emit C at the very start of the iteration after next, before anything else in it; if the sequence ends before that iteration, that C is never emitted
   * if the number is 4 or less, emit D at the very start of the iteration that many iterations later (a 1 means the next iteration), before anything else in it; if several Ds are due in the same iteration emit one D for each, after any C due in that iteration; a D due after the last iteration is never emitted
   * emit the number of As multiplied by the number of Bs emitted so far, plus the number of `tick` calls made so far, plus the number of Cs emitted so far, plus the number of Ds emitted so far, plus V (every count includes this iteration, and letters are counted as actually emitted)
