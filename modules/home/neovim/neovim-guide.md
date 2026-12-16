# Neovim guide: general Vim skills + your NixOS config

This guide has two halves that are woven together: how Vim-style editing works in general, and exactly what *your* config adds on top (Telescope, Harpoon, Oil, Neogit, LSP, and so on). Where something is custom to your setup it says **(your config)**.

## 0. Notation

| Written | Means |
|---|---|
| `<leader>` | **Space** (set in `keymaps.lua`) |
| `<C-x>` | Ctrl + x |
| `<S-x>` | Shift + x |
| `<CR>` | Enter |
| `<Esc>` | Escape |
| `<BS>` | Backspace |
| `<Tab>` | Tab |

`<leader>sf` means: press Space, then `s`, then `f`, quickly. Your `timeoutlen` is 300 ms, so a sequence that is typed too slowly gets cut off. If you pause after Space, **which-key** pops up a menu of everything that can follow. That menu is the best discovery tool you have. `<leader>sk` searches every keymap by name.

---

## 1. The mental model

Neovim is **modal**: the same key does different things depending on the mode.

| Mode | How to enter | What it is for |
|---|---|---|
| **Normal** | `<Esc>` (you start here) | Moving and giving commands. You spend most of your time here. |
| **Insert** | `i a I A o O` | Typing text like a normal editor. |
| **Visual** | `v` (characters), `V` (whole lines), `<C-v>` (rectangle) | Select text, then act on it. |
| **Command** | `:` | Ex commands such as `:w`, `:q`, `:%s/a/b/g`. |
| **Terminal** | `<leader>t` | A shell inside nvim (opens ready to type). `<Esc><Esc>` goes back to Normal **(your config)**. |

The habit to build: **rest in Normal mode.** Enter Insert only to type something, then leave straight away. Your status line (bottom left) always shows the current mode.

### The grammar

Normal-mode commands are sentences: **operator + (count) + motion/text object**.

| Operator | Does |
|---|---|
| `d` | delete (cut) |
| `c` | change (delete, then enter Insert) |
| `y` | yank (copy) |
| `>` `<` | indent / outdent |
| `=` | auto-indent |
| `gu` `gU` `g~` | lowercase / UPPERCASE / toggle case |

Combine them with a motion: `dw` deletes a word, `d3j` deletes this line and 3 below, `y$` yanks to end of line, `ci"` changes the text inside quotes. Doubling the operator acts on the whole line: `dd`, `yy`, `cc`, `>>`.

Once you know \~6 operators and \~15 motions you know \~90 commands. That is why Vim feels like it multiplies.

---

## 2. hjkl and moving around

```
        k
        ↑
   h ←     → l
        ↓
        j
```

`h` left, `j` down, `k` up, `l` right. They keep your hands on the home row. (The arrow keys work, but resist them.) Your relative line numbers exist so that vertical moves are countable: if the line you want shows `7` in the gutter, press `7j`. Combined with operators: `d7j`, `y4k`, `>5j`. With line wrap on (`<leader>w`, section 4), a bare `j` / `k` moves one *screen* line so wrapped text is not skipped, while a counted `5j` still moves 5 real lines **(your config)**.

### Motions worth learning in this order

**Week 1: the basics**

| Keys | Moves to |
|---|---|
| `h j k l` | one character / line |
| `w` / `b` / `e` | next word start / previous word start / word end |
| `0` / `^` / `$` | line start / first non-blank / line end |
| `gg` / `G` | top / bottom of file (`42G` or `:42` = line 42) |
| `<C-d>` / `<C-u>` | half page down / up (your config recentres the cursor) |
| `{` / `}` | previous / next blank line (paragraph) |

**Week 2: jump precisely**

| Keys | Moves to |
|---|---|
| `f{char}` / `F{char}` | next / previous occurrence of that character on the line |
| `t{char}` / `T{char}` | just before it |
| `;` / `,` | repeat that `f`/`t` forward / backward |
| `%` | matching bracket |
| `H` `M` `L` | top / middle / bottom of the screen |
| `zz` | scroll so the cursor line is centred |
| `<C-o>` / `<C-i>` | back / forward through your jump history (jump to a definition, then `<C-o>` returns) |
| `*` | search for the word under the cursor. **(your config)**: the cursor stays where it is; press `n` to jump to the next match. |

`W B E` (capital) treat punctuation-separated chunks as one word. `WORDS` are handy for paths and URLs.

### Practise without risk

Your config includes **vim-be-good**, a game that drills exactly these skills:

```
:VimBeGood
```

Fifteen minutes a day for a week does more than any amount of reading. Also run `:Tutor` once (built-in interactive tutorial, ~30 min).

---

## 3. Editing

### Getting into Insert mode

| Key | Starts typing... |
|---|---|
| `i` / `a` | before / after the cursor |
| `I` / `A` | at the start / end of the line |
| `o` / `O` | on a new line below / above |
| `cw` `ciw` `cc` | after deleting a word / the word under the cursor / the line |

### Text objects: the superpower

After `d`, `c`, `y`, `v` you can name a *thing* instead of a motion. `i` = **inside**, `a` = **around** (includes the delimiters/space).

| Object | Examples | Meaning |
|---|---|---|
| `w` | `diw`, `daw` | word |
| `"` `'` `` ` `` | `ci"`, `da'` | quoted string |
| `(` `)` `b` | `ci(`, `dab` | parentheses |
| `{` `}` `B` | `ci{`, `diB` | braces |
| `[` `]` | `yi[` | brackets |
| `<` `>` / `t` | `cit`, `dat` | HTML/XML tag |
| `p` | `dap`, `yip` | paragraph |

Your config adds **treesitter text objects** (they understand code structure, see section 10):

| Keys | Object |
|---|---|
| `af` / `if` | around / inside a function |
| `ac` / `ic` | around / inside a class |
| `aa` / `ia` | around / inside an argument |
| `ab` / `ib` | around / inside a block |

So `dif` empties a function body, `vaf` selects a whole function, `cia` changes one argument.

### Repeating and undoing

| Keys | Does |
|---|---|
| `.` | repeat the last change. Together with text objects this is the most valuable key in Vim. |
| `u` / `<C-r>` | undo / redo |
| `U` | undo all changes on the last line |
| `<leader>u` | **Undotree** panel **(your config)**. Undo is a *tree*, so you can get back to a state you thought was lost. Your undo history even survives reboots (`undofile`). |

### Registers and the clipboard

Everything you delete or yank goes into a register. In your config `clipboard = unnamedplus`, so **the default register *is* your system clipboard**: `y` copies to Wayland's clipboard, `p` pastes from it.

The catch: `d`, `c` and `x` *also* overwrite the clipboard. Your config adds escape hatches:

| Keys | Does | Where |
|---|---|---|
| `<leader>d{motion}` | delete without touching the clipboard | normal + visual |
| `<leader>c{motion}` / `<leader>C` | change without touching the clipboard | normal + visual |
| `p` in visual mode | paste over a selection **without** replacing your clipboard with the old text | visual |
| `<leader>y` / `<leader>Y` | explicit yank to the system clipboard | normal + visual |

Extras: `"ayy` yanks a line into register `a`, `"ap` pastes it. `:reg` lists registers.

### Visual mode

`v` characters, `V` lines, `<C-v>` a column block. Extend with any motion, then act: `d`, `y`, `c`, `>`, `U`.

Your config adds:

| Keys | Does |
|---|---|
| `<` / `>` | indent but **stay selected**, so you can tap repeatedly |
| `J` / `K` | move the selected lines down / up (and re-indent) |
| `gc` | toggle comments on the selection (section 10) |

Column editing: `<C-v>` select a column, `I` type text, `<Esc>`. The text appears on every line. (`A` appends at the end.)

### Search and replace

| Keys | Does |
|---|---|
| `/text` then `<CR>` | search forward. `?text` searches backward. |
| `n` / `N` | next / previous match (your config keeps the cursor centred) |
| `*` | search for the word under the cursor (your config keeps the cursor in place; `n` jumps) |
| `:%s/old/new/g` | replace in the whole file |
| `:%s/old/new/gc` | same, but ask for each one (`y` yes, `n` no, `a` all, `q` quit) |
| `:s/old/new/g` | current line only (or select lines first, then `:` and `s/...`) |
| `:g/pattern/d` | delete every line matching `pattern` |

Search is case-insensitive until you type a capital letter (`smartcase`). Matches are not left highlighted (`hlsearch` is off) because `incsearch` shows them while you type. For project-wide search use Telescope (section 6).

### Macros: record once, replay many times

1. `qa` starts recording into register `a`.
2. Do the edit (make it work the same way on every line: use `0`, `f`, `w`, `$`, not arrow keys).
3. `q` stops.
4. `@a` replays it, `@@` replays the last one, `20@a` replays 20 times.

### Marks

`ma` sets mark `a` in this file; `` `a `` jumps back to it. `` `` `` jumps to where you were before the last jump.

---

## 4. Files, buffers, windows, terminal

A **buffer** is an open file. A **window** is a viewport on a buffer. A **tab** is a layout of windows. You will use many buffers, a few windows, and almost never tabs. (Neogit uses tabs for commit/log views, which is fine.)

| Keys | Does |
|---|---|
| `:w` / `:q` / `:wq` / `:q!` | save / quit / both / quit and discard. `ZZ` = save and quit. |
| `<C-s>` | save **(your config)**, works in normal and insert mode |
| `:e path` | open a file. `:e .` opens the directory in Oil. |
| `<leader>bn` / `<leader>bp` / `<leader>bd` | next / previous / close buffer **(your config)** |
| `:ls` | list buffers |
| `<C-w>v` / `<C-w>s` | split vertically / horizontally. `<C-w>c` closes a split, `<C-w>o` keeps only this one. |
| `<C-h/j/k/l>` | move between splits **(your config)** |
| `<leader>w` | toggle line wrap for this window **(your config)**. Off by default; when on, lines break at word boundaries and keep their indent. |
| `<leader>t` | open a terminal in a split **(your config)**. `<Esc><Esc>` returns to Normal mode in it. |

**Autosave** is on **(your config)**: a file with a name is written 1 second after you leave Insert mode or change something in Normal mode. So `:w` is rarely needed, and you may never see the "unsaved changes" error. Unnamed scratch buffers and special buffers (terminals, Oil, Neogit) are not auto-saved. Focus loss (switching windows) also drops you out of Insert mode.

Your options: relative + absolute line numbers, 2-space indent (4 for Python, C, C++, Rust), no line wrap by default (`<leader>w` toggles it), a ruler at column 120, 8 lines of scroll margin, mouse enabled.

---

## 5. Finding things: Telescope **(your config)**

Telescope is a fuzzy finder. Type a few characters of anything, results narrow instantly, `<CR>` opens. Everything search-related lives under `<leader>s`.

| Keys | Finds |
|---|---|
| `<C-p>` or `<leader>sf` | files (includes dotfiles) |
| `<leader>sg` | text in the whole project (live grep, uses ripgrep) |
| `<leader>sw` | the word under the cursor, project-wide |
| `<leader>sb` | open buffers |
| `<leader>s.` | recently opened files |
| `<leader>sr` | resume the last search (very handy) |
| `<leader>ss` / `<leader>sS` | symbols in this file / in the workspace (functions, classes...) |
| `<leader>sd` | diagnostics (errors and warnings) |
| `<leader>st` | `TODO` / `FIXME` comments |
| `<leader>sh` | help pages. Try `<leader>sh` then type a command you are curious about. |
| `<leader>sk` | all keymaps |
| `<leader>sn` | files in your nvim config directory |

Inside the Telescope prompt:

| Keys | Does |
|---|---|
| `<C-j>` / `<C-k>` | move down / up the results **(your config)** |
| `<CR>` | open |
| `<C-x>` / `<C-v>` / `<C-t>` | open in a horizontal split / vertical split / tab (Telescope defaults) |
| `<Tab>` | mark an item (default) |
| `<C-q>` | send results to the quickfix list **(your config)**. |
| `<Esc>` | close |

`node_modules`, `.git/`, caches, `result/` and `.direnv/` are ignored.

---

## 6. Harpoon **(your config)**

Telescope is for *finding* files. Harpoon is for the 3 to 5 files you are *actively working on right now*: numbered slots you can jump to instantly, like browser tabs for one task. The list is remembered per project directory.

| Keys | Does |
|---|---|
| `<leader>a` | add the current file to the list |
| `<C-e>` | open the Harpoon menu |
| `<C-1>` ... `<C-4>` | jump to slot 1 to 4 |
| `<C-S-p>` / `<C-S-n>` | previous / next file in the list |

The menu is an ordinary buffer: `dd` removes an entry, `dd` + `p` reorders, `<CR>` opens the file under the cursor, `q` or `<Esc>` closes it.

Typical flow: open `main.py`, `<leader>a`. Open `utils.py`, `<leader>a`. Open `test_main.py`, `<leader>a`. Now `<C-1>`, `<C-2>`, `<C-3>` flip between them with no search.

> `<C-1>` and `<C-S-p>` can only be told apart from plain keys if the terminal supports the kitty keyboard protocol. Kitty does, so it works for you. In a terminal that doesn't, these bindings may not register, and the fallback is `<leader>sb` or the Harpoon menu.

---

## 7. Files as text: Oil **(your config)**

Oil shows a directory as a normal buffer, one file per line. You manage files by *editing text*, then save to apply.

| Keys | Does |
|---|---|
| `<leader>e` | Oil in a floating window |
| `<leader>E` | Oil as a full buffer |
| `<CR>` | open file / enter directory |
| `-` or `<BS>` | go up a directory |
| `_` | jump to the working directory |
| `<C-s>` / `<C-t>` | open in a vertical split / tab |
| `<C-p>` | preview |
| `g.` | show / hide dotfiles |
| `gs` | change sort order |
| `gx` | open with the default external app |
| `` ` `` | `:cd` to this directory |
| `g\` | show the trash |
| `g?` | help |
| `q` or `<C-c>` | close |

| To... | Do this, then `:w` and confirm |
|---|---|
| rename | edit the name on its line |
| delete | `dd` the line (it goes to your trash, not gone forever) |
| move | `dd` the line, open the destination directory, `p` |
| copy | `yy`, go to the destination, `p`, then edit the name |
| create | open a new line, type a name. A trailing `/` makes a directory. |

Nothing touches the disk until you save, and Oil shows what it is about to do first.

---

## 8. Git **(your config)**

Three tools, three jobs:

| Tool | Job | Keys |
|---|---|---|
| **gitsigns** | the gutter: see and act on changes *in the file you're editing* | `<leader>gs` etc. |
| **Neogit** | the Source Control panel: stage, commit, push, log, branches | `<leader>gg` etc. |
| **Diffview** | side-by-side diffs and file history | `<leader>gD` etc. |

### gitsigns: in the file

Gutter marks: `│` added or changed, `_` deleted, `┆` untracked.

| Keys | Does |
|---|---|
| `]c` / `[c` | next / previous changed hunk |
| `<leader>gp` | preview the hunk |
| `<leader>gs` | stage the hunk |
| `<leader>gr` | reset (discard) the hunk |
| `<leader>gb` | blame the current line |
| `<leader>gd` | diff this file against the index |

### Neogit: the everyday workflow

1. `<leader>gg` opens the status buffer.
2. Move to a file (`j`/`k`), `<Tab>` to expand it and see the diff.
3. `s` stages the file or hunk under the cursor, `u` unstages. `S` stages everything, `U` unstages everything. `x` discards the change under the cursor.
4. `c` then `c` opens the commit editor (in a new tab). Write the message, then **`<C-c><C-c>`** to commit or **`<C-c><C-k>`** to abort.
5. `P` opens the **push** menu. Choose the target it lists (usually `p` for your push remote or `u` for upstream).
6. `p` opens the **pull** menu, same idea.
7. `q` closes.

Other menus from the status buffer: `l` log, `b` branches, `Z` stash, `X` reset. Tapping a menu key shows its options on screen. You never have to remember them.

> Note: the comment at the top of `neogit.lua` says "`p p` = push, `P p` = pull". Neogit's real defaults are the other way round: **`P` is push, `p` is pull**. This guide uses the real keys.

Direct shortcuts that skip the status buffer:

| Keys | Opens |
|---|---|
| `<leader>gg` | status |
| `<leader>gl` | log graph (your visual git tree) |
| `<leader>gc` | commit menu |
| `<leader>gP` | push menu |
| `<leader>gB` | branch menu |

### Diffview

| Keys | Does |
|---|---|
| `<leader>gD` | diff of the whole working tree |
| `<leader>gH` | history of the current file (see every commit that touched it) |
| `<leader>gX` | close Diffview |

Inside Diffview: `<Tab>` / `<S-Tab>` next / previous file, `]c` / `[c` next / previous change, `q` closes.

### Git without leaving the keyboard: a worked example

```
edit some files                  (autosave handles saving)
<leader>gg                       status
j j <Tab>                        look at a diff
s                                stage it (or S for all)
c c                              write message, then <C-c><C-c>
P  then pick the target          push
```

For anything exotic, `<leader>t` opens a terminal and plain `git` works as always.

---

## 9. Code intelligence **(your config)**

### Language servers (LSP)

Language servers give you completion, go-to-definition, rename, diagnostics. Enabled: **clangd** (C/C++), **pyright** (Python), **glsl_analyzer** (shaders), **cmake**, **nixd** (Nix), **hyprls** (Hyprland config) and **lua_ls** (Lua). These keys only exist in buffers where a server is attached:

| Keys | Does |
|---|---|
| `gd` | go to definition (use `<C-o>` to come back) |
| `gD` | go to declaration |
| `gr` | find all references |
| `gI` | go to implementation |
| `gt` | go to type definition |
| `K` | hover docs |
| `<leader>cs` | signature help (what arguments does this function take?) |
| `<leader>rn` | rename symbol everywhere |
| `<leader>ca` | code action (quick fixes, auto-imports) |
| `<leader>cf` | format the file: Prettier for web/data files, otherwise the language server (see Formatting below) |
| `<leader>ci` | toggle inlay hints |

### Diagnostics

| Keys | Does |
|---|---|
| `]d` / `[d` | next / previous diagnostic, with a popup |
| `<leader>xd` | show the full diagnostic message under the cursor |
| `<leader>xl` | toggle showing the message on its own lines under the cursor line, instead of inline at the end |
| `<leader>q` | put this buffer's diagnostics in the location list |
| `<leader>sd` | search diagnostics with Telescope |
| `<leader>xx` | Trouble: workspace diagnostics panel |
| `<leader>xb` | Trouble: this buffer only |
| `<leader>xs` | Trouble: symbols |
| `<leader>xq` | Trouble: quickfix list |

Pylint is **off** by default (pyright is always on). `:PylintToggle` turns it on for extra checks; `:PylintStatus` shows the state.

### Formatting and Prettier

A **formatter** rewrites a file into one consistent style (indentation, quotes, spacing, line wrapping) so you never do it by hand. **Prettier** is the standard one for web and data files. conform.nvim is the plugin that runs it for you.

`<leader>cf` formats the current file, and it only runs when you press it (nothing happens on save):

| File type | Formatted by |
|---|---|
| JavaScript, TypeScript (and JSX/TSX), CSS, SCSS, HTML, JSON, JSONC, YAML, Markdown | **Prettier** |
| anything else with a language server that can format (C/C++ via clangd, Lua via lua_ls...) | the language server |
| Python, Nix, shell | nothing yet (see section 13) |

If nothing can format the file you get a short "no formatter" message, and the file is left alone. The list of Prettier file types is at the top of `plugins/formatting.lua`.

### Completion

The popup appears as you type. Sources, in priority: LSP, snippets, file paths, then words from visible buffers.

| Keys | Does |
|---|---|
| `<C-j>` / `<C-k>` | next / previous item |
| `<Tab>` | accept the item, or jump to the next snippet placeholder |
| `<S-Tab>` | previous snippet placeholder |
| `<CR>` | accept **only** if you selected something, otherwise a normal newline |
| `<C-e>` | dismiss |
| `<C-b>` / `<C-f>` | scroll the docs popup |
| `<C-CR>` | force the popup open |

Completion is turned off inside comments and in Oil buffers.

### Treesitter

Treesitter parses your code into a syntax tree. You get accurate highlighting plus **structure-aware** motions. (Highlighting and the selection keys below are built into Neovim 0.12 itself; the plugins add the parsers, indenting and text objects.)

| Keys | Does |
|---|---|
| `van` | select the syntax node under the cursor (`v` to start, then `an`). In Visual mode, `an` again grows to the parent node. |
| `in` | in Visual mode: shrink to the child node |
| `]n` / `[n` | in Visual mode: select the next / previous sibling node |
| `]f` / `[f` | next / previous function |
| `]F` / `[F` | next / previous function end |
| `]c` / `[c` | next / previous class (inside a git repo `]c`/`[c` are git hunks instead, see section 13) |
| `]a` / `[a` | next / previous argument |
| `<leader>xp` / `<leader>xP` | swap an argument with the next / previous one |
| `af` `if` `ac` `ic` `aa` `ia` `ab` `ib` | text objects (see section 3) |

---

## 10. Editing helpers **(your config)**

### Toggle comments: `gcc`, `gc` and `gbc`

Comment.nvim works for **every language**: it picks `//`, `#`, `--`, `"` and so on from the file type.

| Keys | Does |
|---|---|
| `gcc` | toggle a comment on the current line (`3gcc` = this line and the next 2) |
| `gc{motion}` | toggle comments over a motion or text object: `gcj` (this line and the one below), `gc3j`, `gcip` (paragraph), `gcif` (function body) |
| `gc` (Visual mode) | toggle every selected line |
| `gbc` | toggle a block comment `/* ... */` on the current line |
| `gb{motion}` / `gb` (Visual) | block-comment a motion / the selection |

If **all** the selected lines are commented they get uncommented; if it's a **mix**, they all get commented.

### Surround (nvim-surround)

| Keys | Does | Example |
|---|---|---|
| `ysiw"` | surround the word with `"` | `hello` becomes `"hello"` |
| `yss)` | surround the whole line with `()` | |
| `cs"'` | change surrounding `"` to `'` | `"a"` becomes `'a'` |
| `ds"` | delete the surrounding `"` | |
| `S"` (visual) | surround the selection | |

### Auto-pairs

Typing `(`, `[`, `{`, `"`, `'` or `` ` `` inserts the closing partner; pressing Enter between `{}` gives an indented blank line. `<M-e>` (Alt+e) wraps the word to the right of the cursor in the next pair you type.

### Multiple cursors (vim-visual-multi)

| Keys | Does |
|---|---|
| `<C-n>` | select the word under the cursor; press again to add the next match (like `Ctrl+D` in VSCode) |
| `<C-Down>` / `<C-Up>` | add a cursor on the line below / above |
| `n` / `N` | next / previous occurrence |
| `q` | skip this one |
| `Q` | remove this cursor |
| `<Tab>` | switch between cursor mode and extend mode |
| `<Esc>` | leave multi-cursor mode |

While in multi-cursor mode, normal Vim commands (`c`, `i`, `A`, `d`...) apply at every cursor.

### TODO comments

Comments containing `TODO`, `FIXME`, `HACK`, `NOTE` and so on are highlighted. `]t` / `[t` jump between them, `<leader>st` lists them all.

### Markdown rendering (render-markdown.nvim)

In markdown files, headings, code blocks, tables, checkboxes and links are drawn prettily in the buffer. `<leader>mr` toggles between that rendered view and plain text. While you are in Insert mode the raw text is always shown, so editing is never awkward. Settings live in `plugins/markdown.lua`.

---

## 11. VSCode to Neovim translation

| VSCode | Neovim |
|---|---|
| `Ctrl+P` quick open | `<C-p>` |
| `Ctrl+Shift+F` search in files | `<leader>sg` |
| `Ctrl+Shift+O` go to symbol | `<leader>ss` |
| `Ctrl+T` workspace symbol | `<leader>sS` |
| `F12` go to definition | `gd` |
| `Shift+F12` find references | `gr` |
| `F2` rename | `<leader>rn` |
| `Ctrl+.` quick fix | `<leader>ca` |
| `Shift+Alt+F` format | `<leader>cf` |
| `Ctrl+S` save | `<C-s>` (or just wait: autosave) |
| `Ctrl+Q` toggle comment (your VSCodium bind) | `gcc` (line), `gc` in Visual mode (selection) |
| `Ctrl+D` next occurrence / multi-cursor | `<C-n>` |
| `Alt+Up/Down` move line | `J` / `K` in Visual mode |
| Explorer sidebar | `<leader>e` (Oil) |
| Source Control panel | `<leader>gg` |
| Git graph / timeline | `<leader>gl` / `<leader>gH` |
| Problems panel | `<leader>xx` |
| Terminal panel | `<leader>t` |
| Open editors / tabs | `<leader>sb`, Harpoon `<C-1>`..`<C-4>` |
| Run Python file | `<C-space>` in a Python buffer |
| Undo history | `<leader>u` |

---

## 12. Your custom keys on one page

**General**

| Keys | Mode | Does |
|---|---|---|
| `<C-s>` | n, i | save |
| `gcc` / `gc` | n / v | toggle comment (line / selection) |
| `<C-d>` / `<C-u>` | n | half page, cursor centred |
| `n` / `N` | n | next / previous match, centred |
| `*` | n | highlight word without jumping |
| `<Esc>` | n | clear search highlight |
| `<C-h/j/k/l>` | n | move between splits |
| `<leader>w` | n | toggle line wrap |
| `j` / `k` | n, x | move by screen line (a counted `5j` still moves real lines) |
| `<leader>bn/bp/bd` | n | next / previous / close buffer |
| `J` / `K` | v | move selection down / up |
| `<` / `>` | v | indent, keep selection |
| `p` | v | paste without clobbering the clipboard |
| `<leader>y` / `<leader>Y` | n, v | yank to the system clipboard |
| `<leader>d` | n, v | delete without yanking |
| `<leader>c` / `<leader>C` | n, v | change without yanking |
| `<leader>t` | n | terminal in a split |
| `<Esc><Esc>` | t | leave terminal mode |
| `<C-space>` | n | run the Python file in a right-hand terminal split |
| `<leader>nn` | n | open the nvim config directory |
| `<leader>u` | n | Undotree |
| `<leader>mr` | n | toggle markdown rendering / plain text |

**Search**: `<C-p>` `<leader>sf sg sw sb sh sk sd sr s. ss sS sn st`
**Harpoon**: `<leader>a` `<C-e>` `<C-1>`..`<C-4>` `<C-S-p>` `<C-S-n>`
**Oil**: `<leader>e` `<leader>E`
**Git**: `<leader>gg gl gc gP gB gD gH gX` plus `<leader>gs gr gb gd gp` and `]c [c`
**Code**: `gd gD gr gI gt K <leader>cs rn ca cf ci` `]d [d` `<leader>xd xl q` `<leader>xx xb xs xq`
**Other**: `]t [t` `]f [f ]a [a` `<leader>xp xP`

---

## 13. Quirks in the current config

These are places where two bindings compete. None are fatal, but they explain "why didn't that work?" moments. Worth tidying up at some point.

1. **`]c` / `[c` do two jobs.** In a file inside a git repo they jump between git hunks (gitsigns). Outside a repo they jump between classes (treesitter).
2. **The Neogit comment is backwards.** The comment at the top of `neogit.lua` says "`p p` = push, `P p` = pull". Neogit's real defaults are the other way round: **`P` is push, `p` is pull**. This guide uses the real keys.
3. **Black is installed but not wired up.** `black` (a Python formatter) is in `extraPackages` but nothing calls it, so `<leader>cf` does nothing in Python files (pyright doesn't format). Adding `python = { 'black' }` to `formatters_by_ft` in `plugins/formatting.lua` would fix that.

Fixed since the first version of this guide: `<leader>e` is now only Oil (diagnostic message moved to `<leader>xd`), signature help moved from `<C-k>` to `<leader>cs` so `<C-k>` always means "window up", `<leader>nn` opens the real config folder, `<C-space>` is only "run Python" now, and Prettier works through `<leader>cf`.

---

## 14. A learning plan that works

You already have a heavy toolkit. Don't try to absorb it all at once.

| When | Focus |
|---|---|
| **Days 1 to 3** | `:Tutor`. Live in Normal mode. `hjkl`, `w b e`, `0 $`, `i a o`, `dd`, `u`. Turn off arrow keys in your head. |
| **Week 1** | `:VimBeGood` 10 minutes a day. Add `dw`, `cw`, `ciw`, `ci"`, `.`. Use `<C-p>` and `<leader>sg` instead of the mouse. |
| **Week 2** | Counts (`5j`, `d3w`), `f`/`t`, `%`, `V` + motion, `>`/`<`, `/` + `n`. Start using `<leader>gg` for every commit. |
| **Week 3** | Text objects everywhere. Harpoon for your current task. Oil for file management. `gd`, `<C-o>`, `<leader>rn`. |
| **Week 4** | Macros (`q`), `:%s`, registers, `<C-n>` multi-cursor, treesitter objects (`vaf`, `cia`). |

Two rules that make it stick:

1. **When you reach for the mouse, stop and look up the keyboard way.** Spend 20 seconds with `<leader>sk` or which-key. Next time it's muscle memory.
2. **Notice repetition.** If you do the same edit three times, it's a `.` or a macro.

Help is always one key away: `:help {topic}` or `<leader>sh`.
