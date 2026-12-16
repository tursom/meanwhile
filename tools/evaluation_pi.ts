// The RPC parent is the only executor. Never fall back to Pi's shell.
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { Type } from 'typebox';

export default function (pi: ExtensionAPI) {
    function restricted() {
        const active = pi.getActiveTools();
        const tool = pi.getAllTools().find(t => t.name === 'bash');
        return active.length === 1 && active[0] === 'bash' && tool?.exposure === 'model-only'
            && tool.sourceInfo.scope === 'temporary';
    }

    pi.on('session_start', (_event, ctx) => {
        if (ctx.mode === 'rpc') ctx.ui.notify(restricted() ? 'bash-ready' : 'invalid-tools');
    });
    // An ordinary custom prompt still includes Pi's cwd section.
    pi.on('before_agent_start', event => ({ systemPrompt: event.systemPromptOptions.customPrompt }));
    pi.on('turn_start', (_event, ctx) => {
        if (ctx.mode !== 'rpc' || !restricted()) ctx.abort();
    });
    pi.on('user_bash', () => { throw new Error('Unavailable'); });

    pi.registerTool({
        name: 'bash', label: 'bash', exposure: 'model-only', executionMode: 'sequential',
        description: 'Run one permitted CLI command. Literal stdin via heredoc, <<< or printf |. '
            + 'Private JSON files via cat > name.json <<EOF. No shell, expansions, other files or network.',
        parameters: Type.Object({
            command: Type.String(),
            timeout: Type.Optional(Type.Number({ description: 'Timeout in seconds' })),
        }, { additionalProperties: false }),
        async execute(id, call, signal, _update, ctx) {
            if (ctx.mode !== 'rpc' || !restricted()) throw new Error('Unavailable');
            const reply = await ctx.ui.input('bash', JSON.stringify({ id, call }), { signal });
            if (!reply) throw new Error('Disconnected');
            const { text, exit } = JSON.parse(reply);
            if (exit) throw new Error(`${text}\nCommand exited with code ${exit}`);
            return { content: [{ type: 'text', text: text || '(no output)' }], details: undefined };
        },
    });
}
