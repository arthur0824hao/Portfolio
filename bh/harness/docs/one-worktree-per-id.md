# IR｜一個 ID 一個 worktree

一個 ID 一個 worktree（IR，全部席位；Arthur 2026-10-12 22:36「一個ID只能有一個worktree」「每個ID維護自己的worktree 然後用branch跟別的worktree/branch交流」；範圍＝每個 repo，c25r3-G2）：每個 ID 在每個 repo 只維護一個 worktree，工作切 branch，和其他 ID 用 branch 交流（PR／merge）；PR 合入後刪 branch、worktree 留著。部署 checkout（例：WB stage）由部署 owner 維護，不算席位 worktree。多出來的 worktree 由 owner 當輪代謝並附讀回（df、git worktree list）。
