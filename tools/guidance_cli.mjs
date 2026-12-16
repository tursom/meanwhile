// Pi model transport only. No AgentSession, resource loader, commands or tool dispatcher.
import { createInterface } from 'node:readline';

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
const send = value => process.stdout.write(JSON.stringify(value) + '\n');
const receive = async () => JSON.parse((await lines.next()).value);

async function main() {
    const { ModelRuntime, createBashToolDefinition } = await import(`${process.argv[2]}/dist/index.js`);
    const { ReadOnlyAuthStorage } = await import(`${process.argv[2]}/dist/core/auth-storage.js`);
    const { model: spec, systemPrompt, limit } = await receive();
    const runtime = await ModelRuntime.create({ credentials: new ReadOnlyAuthStorage(), allowModelNetwork: false });
    const slash = spec.indexOf('/');
    const model = runtime.getModel(spec.slice(0, slash), spec.slice(slash + 1));
    if (!model) throw Error('model unavailable');

    // Take only the built-in schema. Never pass a model string to any Pi executor,
    // even on a protocol error. The sole execution path is the parent allowlist.
    const { name, parameters } = createBashToolDefinition(process.cwd(), {
        exposeSessionEnvironment: false,
        operations: { exec() { throw Error('disabled'); } },
    });
    if (name !== 'bash') throw Error('unexpected tool');
    const description = 'Run one permitted CLI command. Literal stdin via heredoc, <<< or printf |. '
        + 'Private JSON files via cat > name.json <<EOF. No shell, expansions, other files or network.';
    const messages = [];
    const context = { systemPrompt, messages, tools: [{ name, parameters, description }] };
    for (;;) {
        const { player } = await receive();
        if (typeof player !== 'string') return;
        messages.push({ role: 'user', content: player, timestamp: Date.now() });
        let remaining = limit;
        for (;;) {
            const reply = await runtime.completeSimple(model, context, { reasoning: 'low', maxRetries: 0 });
            if (!['stop', 'toolUse'].includes(reply.stopReason)) throw Error('incomplete response');
            messages.push(reply);
            const calls = reply.content.filter(c => c.type === 'toolCall');
            if (!calls.length) {
                if (reply.stopReason !== 'stop') throw Error('missing tool call');
                send({ answer: reply.content.filter(c => c.type === 'text').map(c => c.text).join('') });
                break;
            }
            if (calls.length > remaining) return send({ limit: true });
            remaining -= calls.length;
            for (const call of calls) {
                const args = call.arguments;
                if (call.name !== name || typeof args?.command !== 'string'
                    || Object.keys(args).some(k => k !== 'command' && k !== 'timeout')) {
                    throw Error('invalid tool call');
                }
                send({ command: args.command, timeout: args.timeout });
                const { text, exit } = await receive();
                const output = exit ? `${text}\nCommand exited with code ${exit}` : text || '(no output)';
                messages.push({ role: 'toolResult', toolCallId: call.id, toolName: name,
                    content: [{ type: 'text', text: output }], isError: exit !== 0, timestamp: Date.now() });
            }
        }
    }
}

// Never send provider errors, config paths or stack traces over the model channel.
main().catch(() => process.exit(1));
