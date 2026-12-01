-- ── plugins/formatting.lua ───────────────────────────────────────────────────
-- Prettier is a code formatter for web-style files: JavaScript, TypeScript, CSS,
-- HTML, JSON, YAML and Markdown. It rewrites a file into one consistent style
-- (indentation, quotes, line wrapping). conform.nvim is the glue that runs it.
--
-- <leader>cf formats the current file:
--   • filetypes listed below  → run prettier
--   • anything else           → ask the language server to format (clangd, lua_ls, ...)
-- It only runs when you press the key; nothing formats on save.

local ok, conform = pcall(require, 'conform')
if not ok then
  vim.notify('conform.nvim not found — skipping formatter setup', vim.log.levels.WARN)
  return
end

conform.setup({
  formatters_by_ft = {
    javascript      = { 'prettier' },
    javascriptreact = { 'prettier' },
    typescript      = { 'prettier' },
    typescriptreact = { 'prettier' },
    css             = { 'prettier' },
    scss            = { 'prettier' },
    html            = { 'prettier' },
    json            = { 'prettier' },
    jsonc           = { 'prettier' },
    yaml            = { 'prettier' },
    markdown        = { 'prettier' },
  },
  default_format_opts = { lsp_format = 'fallback' },
})

vim.keymap.set('n', '<leader>cf', function()
  conform.format({ async = true })
end, { desc = 'Format file' })
