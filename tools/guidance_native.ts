// Explicitly loaded only by guidance_blind.py. The host owns the client and credentials.
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { Type } from 'typebox';

export default function (pi: ExtensionAPI) {
    pi.on('turn_start', (_event, ctx) => {
        const tools = pi.getActiveTools();
        if (ctx.mode === 'rpc') ctx.ui.notify(JSON.stringify({ tools }));
        if (tools.length !== 1 || tools[0] !== 'story') ctx.abort();
    });

    const object = Type.Object({}, { additionalProperties: true });
    pi.registerTool({
        name: 'story', label: 'client/story', executionMode: 'sequential',
        description: '运行 client/story。程序在私有临时目录运行，仅支持当前目录的 JSON 文件，可跨调用复用。没有 shell 或其他程序。',
        parameters: Type.Object({
            args: Type.Array(Type.String(), { description: '程序名之后的字符串参数' }),
            stdin: Type.Optional(object),
            files: Type.Optional(Type.Record(Type.String(), object, { description: '文件名.json 到 JSON 对象的映射' })),
        }),
        async execute(_id, call, _signal, _update, ctx) {
            // In RPC mode the host, not the player, answers this request.
            if (ctx.mode !== 'rpc') throw new Error('Blind host required');
            const reply = await ctx.ui.input('story', JSON.stringify(call));
            if (!reply) throw new Error('Blind host disconnected');
            const result = JSON.parse(reply);
            if (result.exit) throw new Error(result.text);
            return { content: [{ type: 'text', text: result.text }], details: undefined,
                     terminate: result.terminate === true };
        },
    });
}
