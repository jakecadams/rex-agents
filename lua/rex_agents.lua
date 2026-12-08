-- rex_agents.lua — Rex Lua module for resuming closed AI agent sessions
-- and detaching/reattaching live background panes via native rex.ui.pick.
--
-- Usage in ~/.config/rex/init.lua:
--   require("rex_agents").setup({
--     keys = {
--       resume     = "alt+cmd+r",       -- set to false to disable
--       background = "alt+cmd+b",
--     },
--     recreate_session = true,
--     retention_days   = 30,            -- auto-delete closed rows older than N days (false/0 to keep forever)
--     agents = {
--       claude      = { flags = { "--dangerously-skip-permissions" } },
--       antigravity = { bin = "agy", flags = { "--dangerously-skip-permissions" } },
--     },
--   })

local M = {}

local DEFAULT_KEYS = {
  resume          = "alt+cmd+r",
  background      = "alt+cmd+b",
  delete          = false,
  kill_background = false,
}

local DEFAULT_AGENTS = {
  claude = {
    bin         = "claude",
    resume_flag = "--resume",
    flags       = {},
    shell       = true,
  },
  antigravity = {
    bin         = "agy",
    resume_flag = "--conversation",
    flags       = {},
    shell       = true,
  },
}

local function shell_quote(s)
  return "'" .. tostring(s):gsub("'", "'\\''") .. "'"
end

local function resolve_cli(custom_cli)
  if custom_cli and custom_cli ~= "" then return custom_cli end
  local local_bin = (os.getenv("HOME") or "") .. "/.local/bin/rex-agents"
  local f = io.open(local_bin, "r")
  if f then
    f:close()
    return local_bin
  end
  return "rex-agents"
end

local function merge_agent_config(defaults, user_agents)
  local merged = {}
  for name, cfg in pairs(defaults) do
    merged[name] = {
      bin         = cfg.bin,
      resume_flag = cfg.resume_flag,
      flags       = cfg.flags,
      shell       = cfg.shell,
      command     = cfg.command,
    }
  end
  for name, override in pairs(user_agents or {}) do
    local base = merged[name] or { bin = name, resume_flag = "--resume", flags = {}, shell = true }
    merged[name] = {
      bin         = override.bin or base.bin,
      resume_flag = override.resume_flag or base.resume_flag,
      flags       = override.flags ~= nil and override.flags or base.flags,
      shell       = override.shell ~= nil and override.shell or base.shell,
      command     = override.command or base.command,
    }
  end
  return merged
end

local function build_resume_command(row, agents)
  local cfg = agents[row.harness] or {
    bin         = row.harness,
    resume_flag = "--resume",
    flags       = {},
    shell       = true,
  }

  local argv
  if type(cfg.command) == "function" then
    argv = cfg.command(row)
  elseif type(cfg.command) == "table" then
    argv = {}
    for _, part in ipairs(cfg.command) do
      argv[#argv + 1] = part == "{id}" and row.id or part
    end
  else
    argv = { cfg.bin, cfg.resume_flag, row.id }
    for _, flag in ipairs(cfg.flags or {}) do
      argv[#argv + 1] = flag
    end
  end

  if type(argv) == "string" then
    return { os.getenv("SHELL") or "/bin/zsh", "-ilc", "exec " .. argv }
  end

  if cfg.shell == false then
    return argv
  end

  local quoted = {}
  for _, arg in ipairs(argv) do
    quoted[#quoted + 1] = shell_quote(arg)
  end
  return { os.getenv("SHELL") or "/bin/zsh", "-ilc", "exec " .. table.concat(quoted, " ") }
end

local function load_picker_rows(cli, extra_args)
  local argv = { cli, "picker" }
  for _, a in ipairs(extra_args or {}) do argv[#argv + 1] = a end

  local out, err = rex.exec(argv, { timeout = 10 })
  if out == nil or not out.ok then
    error("rex-agents picker failed: " .. tostring(err or (out and out.stderr)), 0)
  end

  local rows, jerr = rex.json.decode(out.stdout)
  if rows == nil then
    error("invalid rex-agents JSON: " .. tostring(jerr), 0)
  end

  local items, by_id = {}, {}
  for _, row in ipairs(rows) do
    if not row.open then
      by_id[row.id] = row
      items[#items + 1] = {
        id       = row.id,
        title    = row.title,
        subtitle = row.subtitle,
        detail   = row.detail,
        icon     = row.icon or "terminal",
      }
    end
  end
  return items, by_id
end

local function ensure_attached(ctx, target)
  if target ~= ctx.session_id then
    local attached, aerr = rex.call("session.attach", { session_id = target })
    if attached == nil then
      error("session.attach failed: " .. tostring(aerr), 0)
    end
  end
end

function M.setup(opts)
  opts = opts or {}
  local cli = resolve_cli(opts.cli)
  local recreate_session = opts.recreate_session ~= false
  local retention_days = opts.retention_days
  if retention_days == nil then retention_days = 30 end
  local agents = merge_agent_config(DEFAULT_AGENTS, opts.agents)

  local keys = {}
  for k, v in pairs(DEFAULT_KEYS) do keys[k] = v end
  for k, v in pairs(opts.keys or {}) do keys[k] = v end

  -- 1. Send current pane to background (detach without closing process)
  rex.action{
    name     = "background_block",
    title    = "Pane: Send to Background (Keep Running)",
    category = "Pane",
    keywords = "detach hide background minimize keep running close without killing",
    run      = function(ctx)
      if not (ctx.session_id and ctx.block_id) then
        error("no focused pane to send to background", 0)
      end

      -- Preserve a custom tab label onto the block if the block still has the default "shell" label.
      local view = rex.session.view{ session_id = ctx.session_id }
      if view and view.windows then
        for _, w in ipairs(view.windows) do
          local wlabel = w.label or ""
          local custom_wlabel = (wlabel ~= "" and not wlabel:match("^Window ")) and wlabel or nil
          for _, layer in ipairs(w.layers or {}) do
            for _, b in ipairs(layer.blocks or {}) do
              if b.block_id == ctx.block_id and custom_wlabel and (b.label == nil or b.label == "" or b.label == "shell") then
                rex.session.set_block_label{
                  session_id = ctx.session_id,
                  block_id   = ctx.block_id,
                  label      = custom_wlabel,
                }
              end
            end
          end
        end
      end

      local res, err = rex.session.detach_block{
        session_id = ctx.session_id,
        block_id   = ctx.block_id,
      }
      if res == nil then
        error("detach_block failed: " .. tostring(err), 0)
      end

      return { session_id = ctx.session_id, block_id = ctx.block_id, detached = true }
    end,
  }

  -- 2. Unified resume / reattach picker
  rex.action{
    name     = "resume_agent",
    title    = "Agents: Resume or Reattach…",
    category = "Agents",
    keywords = "claude antigravity agy closed background detached tab history restore",
    args     = { id = "string?" },
    run      = function(ctx, args)
      local picker_args = {}
      if type(retention_days) == "number" and retention_days > 0 then
        picker_args = { "--max-age-days", tostring(retention_days) }
      end

      local items, by_id = load_picker_rows(cli, picker_args)

      local picked_id = args.id
      if picked_id == nil then
        if rex.ui == nil then
          error("rex.ui.pick requires Rex Server 1.0+ (API rev 17+); update Rex Server in Settings > Server > Rex Server", 0)
        end

        if #items == 0 then
          rex.ui.pick{
            title       = "No background or closed sessions",
            placeholder = "Send a pane to background or close an agent tab to see it here",
            items       = {},
          }
          return
        end

        -- Call rex.ui.pick directly (never inside pcall) so Rex can pause while you choose.
        local why, detail
        picked_id, why, detail = rex.ui.pick{
          title       = "Resume or reattach",
          placeholder = "Filter by name, session, harness, status, or prompt…",
          items       = items,
        }
        if picked_id == nil then
          if why ~= "cancelled" then
            rex.log("warn", "resume_agent: pick ended (" .. tostring(why) .. ") " .. tostring(detail or ""))
          end
          return
        end
      end

      local row = by_id[picked_id]
      if row == nil then
        if args.id ~= nil then
          error("session not found: " .. tostring(args.id), 0)
        end
        return
      end

      -- Live detached background block -> reattach into its own standalone tab with zero restart.
      if row.kind == "detached" then
        local target = row.session_id
        ensure_attached(ctx, target)

        local temp, terr = rex.session.new_window{
          session_id   = target,
          window_label = row.tab,
          layout = rex.layout.block{
            flavor  = "com.superlogical.terminal.shell",
            options = { command = { "/bin/sleep", "30" } },
          },
        }
        if temp == nil then
          error("new_window failed: " .. tostring(terr), 0)
        end

        local anchor_id = temp.block_ids and temp.block_ids[1]
        local moved, merr = rex.session.move_block{
          session_id      = target,
          block_id        = row.block_id,
          anchor_block_id = anchor_id,
        }
        if moved == nil then
          rex.call("block.close", { session_id = target, block_id = anchor_id })
          error("move_block failed: " .. tostring(merr), 0)
        end

        rex.call("block.close", { session_id = target, block_id = anchor_id })
        rex.session.focus_block{ session_id = target, block_id = row.block_id }
        pcall(rex.client.queue, "session.select", { session_id = target, window_id = temp.window_id })

        return { session_id = target, window_id = temp.window_id, block_id = row.block_id, reattached = true }
      end

      -- Closed agent session -> resume in its previous Rex session (recreating it if destroyed).
      local layout = rex.layout.block{
        flavor  = "com.superlogical.terminal.shell",
        options = {
          cwd     = row.cwd,
          command = build_resume_command(row, agents),
        },
      }

      local listed = rex.call("session.list")
      local sessions = (listed and listed.sessions) or {}
      local target = nil
      for _, s in ipairs(sessions) do
        if s.session_id == row.session_id then
          target = s.session_id
          break
        end
      end

      local prev_label = row.session_label
      if prev_label == "" or prev_label == "?" then prev_label = nil end

      if target == nil and prev_label ~= nil then
        for _, s in ipairs(sessions) do
          if s.label == prev_label then
            target = s.session_id
            break
          end
        end
      end

      local window_id, block_id

      if target == nil and recreate_session and prev_label ~= nil then
        local init_win = { layout = layout }
        if row.tab ~= nil then init_win.window_label = row.tab end
        local created, cerr = rex.call("session.create", {
          label           = prev_label,
          initial_windows = { init_win },
        })
        if created == nil then
          error("session.create failed: " .. tostring(cerr), 0)
        end
        target = created.session_id
        local w = created.initial_windows and created.initial_windows[1]
        window_id = w and w.window_id
        block_id = w and w.block_ids and w.block_ids[1]
      else
        if target == nil then
          target = ctx.session_id or (sessions[1] and sessions[1].session_id)
        end
        if target == nil then
          error("no Rex session available to open resumed agent", 0)
        end

        ensure_attached(ctx, target)

        local created, cerr = rex.session.new_window{
          session_id   = target,
          window_label = row.tab,
          layout       = layout,
        }
        if created == nil then
          error("new_window failed: " .. tostring(cerr), 0)
        end

        window_id = created.window_id
        block_id = created.block_ids and created.block_ids[1]
        if block_id then
          rex.session.focus_block{ session_id = target, block_id = block_id }
        end
      end

      pcall(rex.client.queue, "session.select", { session_id = target, window_id = window_id })
      return { session_id = target, window_id = window_id, block_id = block_id }
    end,
  }

  -- 3. Multi-select delete over closed sessions (palette-only by default; leaves agent transcripts intact)
  rex.action{
    name     = "delete_agents",
    title    = "Agents: Delete Closed Sessions…",
    category = "Agents",
    keywords = "claude antigravity agy delete remove archive hide clear history",
    run      = function(ctx)
      local picker_args = { "--closed" }
      if type(retention_days) == "number" and retention_days > 0 then
        picker_args[#picker_args + 1] = "--max-age-days"
        picker_args[#picker_args + 1] = tostring(retention_days)
      end

      local items = load_picker_rows(cli, picker_args)
      if #items == 0 then
        rex.ui.pick{
          title       = "No closed agent sessions to delete",
          placeholder = "All clear",
          items       = {},
        }
        return
      end

      local ids, why, detail = rex.ui.pick{
        title       = "Delete closed agents",
        placeholder = "Select sessions to remove, then press ⌘Return…",
        multiple    = true,
        confirm     = "Delete",
        items       = items,
      }
      if ids == nil then
        if why ~= "cancelled" then
          rex.log("warn", "delete_agents: pick ended (" .. tostring(why) .. ") " .. tostring(detail or ""))
        end
        return
      end
      if #ids == 0 then return end

      local argv = { cli, "delete", "--ids" }
      for _, id in ipairs(ids) do argv[#argv + 1] = id end

      local out, err = rex.exec(argv, { timeout = 10 })
      if out == nil or not out.ok then
        error("delete failed: " .. tostring(err or (out and out.stderr)), 0)
      end

      return { deleted = #ids }
    end,
  }

  -- 4. Multi-select kill over live detached background panes (palette-only by default)
  rex.action{
    name     = "kill_background_panes",
    title    = "Pane: Kill Background Panes…",
    category = "Pane",
    keywords = "detach background close stop kill terminate running",
    run      = function(ctx)
      local items, by_id = load_picker_rows(cli, { "--detached" })
      if #items == 0 then
        rex.ui.pick{
          title       = "No background panes running",
          placeholder = "All clear",
          items       = {},
        }
        return
      end

      local ids, why, detail = rex.ui.pick{
        title       = "Kill background panes",
        placeholder = "Select running background panes to stop, then press ⌘Return…",
        multiple    = true,
        confirm     = "Kill",
        items       = items,
      }
      if ids == nil then
        if why ~= "cancelled" then
          rex.log("warn", "kill_background_panes: pick ended (" .. tostring(why) .. ") " .. tostring(detail or ""))
        end
        return
      end
      if #ids == 0 then return end

      local killed = 0
      for _, id in ipairs(ids) do
        local row = by_id[id]
        if row and row.session_id and row.block_id then
          ensure_attached(ctx, row.session_id)
          local closed, cerr = rex.call("block.close", {
            session_id = row.session_id,
            block_id   = row.block_id,
          })
          if closed == nil then
            rex.log("warn", "kill_background_panes: block.close failed for " .. row.block_id .. ": " .. tostring(cerr))
          else
            killed = killed + 1
          end
        end
      end

      return { killed = killed }
    end,
  }

  if keys.background then rex.bind(keys.background, "background_block") end
  if keys.resume then rex.bind(keys.resume, "resume_agent") end
  if keys.delete then rex.bind(keys.delete, "delete_agents") end
  if keys.kill_background then rex.bind(keys.kill_background, "kill_background_panes") end
end

return M
