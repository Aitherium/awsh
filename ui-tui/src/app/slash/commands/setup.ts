import { withInkSuspended } from '@aither/ink'

import { t } from '../../../i18n/runtime.js'
import { launchAitherCommand } from '../../../lib/externalCli.js'
import { runExternalSetup } from '../../setupHandoff.js'
import type { SlashCommand } from '../types.js'

export const setupCommands: SlashCommand[] = [
  {
    help: 'run full setup wizard (launches `awsh setup`)',
    name: 'setup',
    run: (arg, ctx) =>
      void runExternalSetup({
        args: ['setup', ...arg.split(/\s+/).filter(Boolean)],
        ctx,
        done: t('slashCmd.setup.setup.done'),
        launcher: launchAitherCommand,
        suspend: withInkSuspended
      })
  },
  {
    aliases: ['auth', 'connect'],
    help: 'sign in or manage accounts (`/login google`, `/auth`, `/auth list`)',
    name: 'login',
    run: (arg, ctx) => {
      const parts = arg.trim().split(/\s+/).filter(Boolean)
      const first = (parts[0] ?? '').toLowerCase()
      const authSubcommands = new Set([
        'add',
        'disconnect',
        'list',
        'logout',
        'priority',
        'refresh',
        'remove',
        'reset',
        'status',
        'upgrade'
      ])
      const aliasMap: Record<string, string> = {
        adk: 'aitherium',
        aither: 'aitherium',
        aitherium: 'aitherium',
        anthropic: 'anthropic',
        chatgpt: 'openai-codex',
        claude: 'anthropic',
        codex: 'openai-codex',
        gemini: 'google-ai-ultra',
        google: 'google-ai-ultra',
        'google-ai-ultra': 'google-ai-ultra',
        openai: 'openai-codex',
        'openai-codex': 'openai-codex',
        ultra: 'google-ai-ultra'
      }
      const mapped = aliasMap[first]
      const args =
        parts.length === 0
          ? ['auth']
          : authSubcommands.has(first)
            ? ['auth', ...parts]
            : mapped
              ? ['auth', 'add', mapped, ...parts.slice(1)]
              : ['auth', 'add', ...parts]

      return void runExternalSetup({
        args,
        ctx,
        done: t('slashCmd.setup.setup.done'),
        launcher: launchAitherCommand,
        suspend: withInkSuspended
      })
    }
  },
  {
    help: 'interactive Fusion tier & BYOK key wizard (`/fusion`, `/fusion key deepseek`, `/fusion status`)',
    name: 'fusion',
    run: (arg, ctx) => {
      const parts = arg.trim().split(/\s+/).filter(Boolean)
      const first = (parts[0] ?? '').toLowerCase()
      const args =
        parts.length === 0 || first === 'setup' || first === 'config' || first === 'wizard'
          ? ['fusion', 'setup']
          : ['fusion', ...parts]

      return void runExternalSetup({
        args,
        ctx,
        done: t('slashCmd.setup.setup.done'),
        launcher: launchAitherCommand,
        suspend: withInkSuspended
      })
    }
  }
]
