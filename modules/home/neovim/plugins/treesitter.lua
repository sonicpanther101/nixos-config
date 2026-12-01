-- ── plugins/treesitter.lua ───────────────────────────────────────────────────
-- Written for the current nvim-treesitter (the "main" rewrite, which needs
-- Neovim 0.12). The old `nvim-treesitter.configs` module no longer exists, which
-- is why the previous version of this file printed "nvim-treesitter not found".
-- Highlighting and incremental selection are now built into Neovim itself;
-- the plugins supply the parsers, queries, indenting and text objects.

-- Register shader file extensions
vim.filetype.add({
  extension = {
    vert = 'glsl', frag = 'glsl', geom = 'glsl',
    comp = 'glsl', tese = 'glsl', tesc = 'glsl', glsl = 'glsl',
  },
})

local ok = pcall(require, 'nvim-treesitter')
if not ok then
  vim.notify('nvim-treesitter not found — skipping treesitter setup', vim.log.levels.WARN)
  return
end

-- Nix bundles every grammar via withAllGrammars, so nothing is installed at runtime.
-- Turn on highlighting (built in) and treesitter indenting for each filetype that has
-- a parser. Filetypes without one (oil, neogit, ...) just keep their normal behaviour.
vim.api.nvim_create_autocmd('FileType', {
  group    = vim.api.nvim_create_augroup('my-treesitter', { clear = true }),
  callback = function(ev)
    if pcall(vim.treesitter.start, ev.buf) then
      vim.bo[ev.buf].indentexpr = "v:lua.require'nvim-treesitter'.indentexpr()"
    end
  end,
})

-- ── Text objects ─────────────────────────────────────────────────────────────
local tx_ok = pcall(require, 'nvim-treesitter-textobjects')
if not tx_ok then
  vim.notify('nvim-treesitter-textobjects not found — skipping text objects', vim.log.levels.WARN)
  return
end

require('nvim-treesitter-textobjects').setup({
  select = { lookahead = true },
  move   = { set_jumps = true },
})

local select = require('nvim-treesitter-textobjects.select')
local move   = require('nvim-treesitter-textobjects.move')
local swap   = require('nvim-treesitter-textobjects.swap')

-- Select: af / if, ac / ic, aa / ia, ab / ib
local selects = {
  af = { '@function.outer',  'Around function' },
  ['if'] = { '@function.inner',  'Inside function' },
  ac = { '@class.outer',     'Around class'    },
  ic = { '@class.inner',     'Inside class'    },
  aa = { '@parameter.outer', 'Around argument' },
  ia = { '@parameter.inner', 'Inside argument' },
  ab = { '@block.outer',     'Around block'    },
  ib = { '@block.inner',     'Inside block'    },
}
for lhs, spec in pairs(selects) do
  vim.keymap.set({ 'x', 'o' }, lhs, function()
    select.select_textobject(spec[1], 'textobjects')
  end, { desc = spec[2] })
end

-- Move: ]f [f ]F [F (functions), ]c [c (classes), ]a [a (arguments)
local moves = {
  { ']f', 'goto_next_start',     '@function.outer',  'Next function start' },
  { ']c', 'goto_next_start',     '@class.outer',     'Next class start'    },
  { ']a', 'goto_next_start',     '@parameter.inner', 'Next argument'       },
  { ']F', 'goto_next_end',       '@function.outer',  'Next function end'   },
  { '[f', 'goto_previous_start', '@function.outer',  'Prev function start' },
  { '[c', 'goto_previous_start', '@class.outer',     'Prev class start'    },
  { '[a', 'goto_previous_start', '@parameter.inner', 'Prev argument'       },
  { '[F', 'goto_previous_end',   '@function.outer',  'Prev function end'   },
}
for _, m in ipairs(moves) do
  vim.keymap.set({ 'n', 'x', 'o' }, m[1], function()
    move[m[2]](m[3], 'textobjects')
  end, { desc = m[4] })
end

-- Swap an argument with its neighbour
vim.keymap.set('n', '<leader>xp', function() swap.swap_next('@parameter.inner') end,
  { desc = 'Swap argument with next' })
vim.keymap.set('n', '<leader>xP', function() swap.swap_previous('@parameter.inner') end,
  { desc = 'Swap argument with previous' })
