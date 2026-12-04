-- ── plugins/markdown.lua ─────────────────────────────────────────────────────
-- render-markdown.nvim draws headings, code blocks, tables, checkboxes and so
-- on prettily inside the buffer. It works through treesitter (the markdown and
-- markdown_inline grammars come with withAllGrammars) and nvim-web-devicons.
--
-- By default it renders in Normal/command/terminal mode and shows the raw text
-- while you are in Insert mode, so editing always happens on plain text.
-- ─────────────────────────────────────────────────────────────────────────────

local ok, render = pcall(require, 'render-markdown')
if not ok then
  vim.notify('render-markdown.nvim not found — skipping markdown rendering', vim.log.levels.WARN)
  return
end

render.setup({
  -- No LaTeX converter is installed, so don't go looking for one.
  latex = { enabled = false },
})

-- Flip between rendered view and plain text for every markdown buffer.
vim.keymap.set('n', '<leader>mr', '<cmd>RenderMarkdown toggle<CR>',
  { silent = true, desc = 'Markdown: toggle rendering' })
