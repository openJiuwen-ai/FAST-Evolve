// Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
// Host-side Cordis plugin for EvoTrias on DeepSeek Harness Desktop:
// registers evotrias_dispatch, configures EvoTrias subagents on agent/created,
// and forwards lifecycle events to `python -m evotrias.hooks deepseek <event>`.

import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'

export const name = 'evotrias-plugin'
export const inject = ['tools', 'subagents', 'agents', 'systemPrompt']

const DISPATCH_TOOL = 'evotrias_dispatch'
const CONFIGURE_RUN_TOOL = 'mcp__evotrias__configure_run'
const EXECUTOR_ROLE = 'evotrias-task-executor'
const VALID_ROLES = [
  'evotrias-init-explorer',
  'evotrias-task-executor',
  'evotrias-meta-guidance-generator',
]
const ROLE_SET = new Set(VALID_ROLES)

const PYTHON_TIMEOUT_MS = 30_000

const DENIED_SUBAGENT_TOOLS = [
  'evotrias_dispatch',
  'subagent',
  'subagent_fork',
  'ask_user_question',
  'send_message',
  'wait_agent',
  'interrupt_agent',
]

const COLLAB_OVERRIDE_NOTE =
  '\n\nNote: `send_message`, `wait_agent`, and `interrupt_agent` are intentionally disabled for this role. '
  + 'Return your final response directly; the host automatically delivers your completion and final message to the parent.'

function resolveDshHome() {
  const raw = process.env.DSH_HOME
  if (raw !== undefined && raw.trim().length > 0) {
    const trimmed = raw.trim()
    if (trimmed === '~') return resolve(homedir())
    if (trimmed.startsWith('~/') || trimmed.startsWith('~\\')) {
      return resolve(join(homedir(), trimmed.slice(2)))
    }
    return resolve(trimmed)
  }
  return resolve(join(homedir(), '.dsh'))
}

function loadAgentBody(dshHome, subagentType) {
  const filePath = join(dshHome, 'evotrias', 'agents', `${subagentType}.md`)
  const text = readFileSync(filePath, 'utf-8').replace(/\r\n/g, '\n')
  if (text.startsWith('---\n')) {
    const end = text.indexOf('\n---\n', 4)
    if (end !== -1) {
      return text.slice(end + 5).trim()
    }
  }
  return text.trim()
}

function toSubagentName(taskId) {
  const normalized = String(taskId || '')
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 32)
  if (!normalized || !/^[a-z]/.test(normalized) || normalized === 'lead') {
    return undefined
  }
  return normalized
}

function extractText(blocks) {
  if (!Array.isArray(blocks)) return ''
  const parts = []
  for (const block of blocks) {
    if (block && typeof block === 'object' && block.type === 'text' && typeof block.text === 'string') {
      parts.push(block.text)
    }
  }
  return parts.join('\n').trim()
}

function dispatchPythonHook(pythonExecutable, dshHome, event, payload, logger) {
  return new Promise((resolvePromise) => {
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      resolvePromise(value)
    }

    let child
    try {
      child = spawn(pythonExecutable, ['-m', 'evotrias.hooks', 'deepseek', event], {
        cwd: dshHome,
        stdio: ['pipe', 'pipe', 'pipe'],
      })
    } catch (error) {
      logger?.error?.(`evotrias-plugin: failed to spawn hook ${event}: ${error?.message ?? error}`)
      finish(null)
      return
    }

    const stdoutChunks = []
    const stderrChunks = []
    const timer = setTimeout(() => {
      logger?.error?.(`evotrias-plugin: hook ${event} timed out after ${PYTHON_TIMEOUT_MS}ms`)
      child.kill()
      finish(null)
    }, PYTHON_TIMEOUT_MS)

    child.stdout.on('data', (chunk) => stdoutChunks.push(chunk))
    child.stderr.on('data', (chunk) => stderrChunks.push(chunk))
    child.on('error', (error) => {
      clearTimeout(timer)
      logger?.error?.(`evotrias-plugin: hook ${event} error: ${error?.message ?? error}`)
      finish(null)
    })
    child.on('close', (code) => {
      clearTimeout(timer)
      const stderr = Buffer.concat(stderrChunks).toString('utf-8').trim()
      if (code !== 0) {
        logger?.error?.(`evotrias-plugin: hook ${event} exited ${code}: ${stderr}`)
        finish(null)
        return
      }
      const stdout = Buffer.concat(stdoutChunks).toString('utf-8').trim()
      if (!stdout) {
        finish(null)
        return
      }
      try {
        finish(JSON.parse(stdout))
      } catch (error) {
        logger?.error?.(`evotrias-plugin: hook ${event} returned invalid JSON: ${error?.message ?? error}`)
        finish(null)
      }
    })

    child.stdin.on('error', () => {})
    child.stdin.end(JSON.stringify(payload))
  })
}

export function apply(ctx, config = {}) {
  const dshHome = resolveDshHome()
  const pythonExecutable =
    typeof config?.pythonExecutable === 'string' && config.pythonExecutable.trim().length > 0
      ? config.pythonExecutable.trim()
      : 'python'
  const logger = ctx.logger
  /** @type {Map<string, { subagentType: string, parentSessionId: string, runId?: string, taskId?: string }>} */
  const trackedChildren = new Map()

  const dispatchTool = {
    name: DISPATCH_TOOL,
    host: 'independent',
    description:
      'Dispatch an EvoTrias subagent (`evotrias-init-explorer`, `evotrias-task-executor`, or `evotrias-meta-guidance-generator`). '
      + 'ALWAYS use this tool instead of `subagent` for all `evotrias-*` roles. '
      + 'Set `background: false` for `evotrias-init-explorer` and `evotrias-meta-guidance-generator` (waits and returns the final result), '
      + 'and `background: true` for `evotrias-task-executor` (runs in the background and notifies you automatically on completion).',
    parameters: {
      type: 'object',
      properties: {
        subagent_type: {
          type: 'string',
          enum: VALID_ROLES,
          description: 'EvoTrias role to dispatch.',
        },
        prompt: {
          type: 'string',
          description: 'Exact dispatch prompt filled from the evolve skill template.',
        },
        background: {
          type: 'boolean',
          description: 'True to run asynchronously in the background (task executors); false to wait for the final result.',
        },
      },
      required: ['subagent_type', 'prompt'],
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        properties: {
          status: { type: 'string', enum: ['started', 'completed'] },
          agent_id: { type: 'string' },
          name: { type: 'string' },
          output: { type: 'string' },
        },
        required: ['status', 'agent_id', 'name'],
      },
      render(_args, value) {
        if (value.status === 'started') {
          return [{ type: 'text', text: `started subagent ${value.name} (${value.agent_id})` }]
        }
        return [{ type: 'text', text: value.output || `subagent ${value.name} completed with no text output` }]
      },
    },
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const parent = exec.agent
      if (!parent) {
        throw new Error(`${DISPATCH_TOOL} requires a calling agent`)
      }
      if (!args || typeof args !== 'object') {
        throw new Error(`${DISPATCH_TOOL} arguments must be an object`)
      }
      const subagentType = typeof args.subagent_type === 'string' ? args.subagent_type.trim() : ''
      if (!ROLE_SET.has(subagentType)) {
        throw new Error(`unknown subagent_type ${JSON.stringify(subagentType)}; expected one of ${VALID_ROLES.join(', ')}`)
      }
      const rawPrompt = typeof args.prompt === 'string' ? args.prompt : ''
      if (!rawPrompt.trim()) {
        throw new Error('prompt must be a non-empty string')
      }

      const isExecutor = subagentType === EXECUTOR_ROLE
      const background = typeof args.background === 'boolean' ? args.background : isExecutor
      const childId = randomUUID()
      let promptText = rawPrompt
      let runId
      let taskId

      if (isExecutor) {
        const hookResult = await dispatchPythonHook(
          pythonExecutable,
          dshHome,
          'pre_tool_use',
          {
            tool_name: DISPATCH_TOOL,
            tool_input: { subagent_type: subagentType, prompt: rawPrompt, background },
            session_id: parent.id,
            agent_id: childId,
          },
          logger,
        )
        if (!hookResult) {
          throw new Error('evotrias pre_tool_use hook returned no allocation; verify session run configuration and evotrias installation')
        }
        if (hookResult.decision === 'block') {
          throw new Error(hookResult.reason || 'Dispatch blocked by evotrias scheduler')
        }
        if (!hookResult.run_id || !hookResult.task_id) {
          throw new Error('evotrias pre_tool_use hook did not return run_id/task_id')
        }
        runId = String(hookResult.run_id)
        taskId = String(hookResult.task_id)
        promptText = `${rawPrompt.trimEnd()}\nrun_id:${runId}\ntask_id:${taskId}\n`
      }

      trackedChildren.set(childId, {
        subagentType,
        parentSessionId: parent.id,
        ...(runId !== undefined ? { runId } : {}),
        ...(taskId !== undefined ? { taskId } : {}),
      })

      const delivery = background ? 'parent' : 'caller'
      const requestedName = background && taskId ? toSubagentName(taskId) : undefined
      const label = taskId ? `${subagentType}:${taskId}` : subagentType

      let activation
      try {
        activation = await ctx.subagents.startActivation({
          provider: 'spawn',
          childId,
          parent,
          label,
          ...(requestedName !== undefined ? { name: requestedName } : {}),
          prompt: [{ type: 'text', text: promptText }],
          signal: exec.signal,
          delivery,
        })
      } catch (error) {
        trackedChildren.delete(childId)
        if (isExecutor && runId) {
          await dispatchPythonHook(
            pythonExecutable,
            dshHome,
            'subagent_end',
            {
              session_id: parent.id,
              run_id: runId,
              agent_id: childId,
              stop_reason: 'error',
              last_assistant_message: `startActivation failed: ${error?.message ?? error}`,
            },
            logger,
          )
        }
        throw error
      }

      if (background) {
        return {
          status: 'started',
          agent_id: activation.childId,
          name: activation.name,
        }
      }

      try {
        const result = await activation.result
        const output = extractText(result?.output)
        if (result?.stopReason && result.stopReason !== 'completed') {
          const detail = result.diagnostic || output || `subagent ended with stopReason=${result.stopReason}`
          throw new Error(detail)
        }
        return {
          status: 'completed',
          agent_id: activation.childId,
          name: activation.name,
          output,
        }
      } finally {
        trackedChildren.delete(childId)
      }
    },
  }

  ctx.effect(() => ctx.tools.register(dispatchTool))

  ctx.on('agent/created', ({ agent }) => {
    const meta = trackedChildren.get(agent.id)
    if (!meta) return

    const body = loadAgentBody(dshHome, meta.subagentType)
    const order = ctx.systemPrompt.getSectionOrder('DEPLOYMENT_PERSONA_PREFIX') + 10
    agent.ctx.systemPrompt.section({
      name: 'evotrias:role',
      order,
      interpolate: false,
      text: `${body}${COLLAB_OVERRIDE_NOTE}`,
    })
    agent.ctx.tools.restrict({ deny: DENIED_SUBAGENT_TOOLS })
  })

  ctx.on('tools/result', (exec, result) => {
    if (exec.name !== CONFIGURE_RUN_TOOL || result.isError) return
    const sessionId = exec.agent?.id
    const toolInput = exec.arguments
    if (!sessionId || !toolInput || typeof toolInput !== 'object') return
    void dispatchPythonHook(
      pythonExecutable,
      dshHome,
      'post_tool_use',
      {
        tool_name: exec.name,
        tool_input: toolInput,
        session_id: sessionId,
      },
      logger,
    )
  })

  ctx.on('subagent/end', (info) => {
    const meta = trackedChildren.get(info.id)
    if (!meta) return
    trackedChildren.delete(info.id)
    if (meta.subagentType !== EXECUTOR_ROLE) return
    void dispatchPythonHook(
      pythonExecutable,
      dshHome,
      'subagent_end',
      {
        session_id: meta.parentSessionId || info.parentSessionId,
        ...(meta.runId !== undefined ? { run_id: meta.runId } : {}),
        agent_id: info.id,
        stop_reason: info.stopReason,
        last_assistant_message: extractText(info.lastAssistantMessage),
      },
      logger,
    )
  })
}
