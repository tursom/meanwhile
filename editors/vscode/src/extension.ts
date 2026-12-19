import { ChildProcess, spawn } from 'node:child_process';
import { once } from 'node:events';
import { access, constants, readFile } from 'node:fs/promises';
import * as vscode from 'vscode';
import {
  CloseAction, ErrorAction, ExecuteCommandRequest, LanguageClient, RevealOutputChannelOn, State,
} from 'vscode-languageclient/node';
import { change, dependencyRoot, readFolders, selector, syncDependencies, watchStandalone } from './sync';

const check = 'meanwhile.checkCurrent';
const restart = 'meanwhile.restartServer';
const name = 'Meanwhile';

// The same command ID is contributed in package.json and advertised via LSP.
// Own the VS Code handler even when the server is down; never register it twice.
class Client extends LanguageClient {
  override registerFeature(feature: Parameters<LanguageClient['registerFeature']>[0]): void {
    if ('registrationType' in feature && feature.registrationType.method === ExecuteCommandRequest.method) return;
    super.registerFeature(feature);
  }
}

interface Status { uri: string; state: string; message: string }

class Service {
  private readonly output = vscode.window.createOutputChannel(name);
  private readonly bar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left);
  private readonly statuses = new Map<string, Status>();
  private readonly resources: vscode.Disposable[] = [];
  private client?: Client;
  private child?: ChildProcess;
  private pending = Promise.resolve();
  private restartId = 0;
  private reason = '语言服务尚未启动';

  constructor(private readonly context: vscode.ExtensionContext) {
    this.bar.name = 'Meanwhile 蓝图检查';
    context.subscriptions.push(this.output, this.bar,
      vscode.commands.registerCommand(check, (uri?: string | vscode.Uri) => this.check(uri)),
      vscode.commands.registerCommand(restart, () => this.restart()),
      vscode.workspace.onDidGrantWorkspaceTrust(() => this.restart()),
      vscode.workspace.onDidChangeWorkspaceFolders(() => this.restart()),
      vscode.workspace.onDidChangeConfiguration(event => {
        if (event.affectsConfiguration('meanwhile.packRoots') || event.affectsConfiguration('meanwhile.dependencyFiles')) {
          void this.restart(true);
        }
      }),
      vscode.workspace.onDidCloseTextDocument(doc => this.statuses.delete(doc.uri.toString())),
      vscode.window.onDidChangeActiveTextEditor(() => this.render()),
    );
  }

  private render(): void {
    const doc = vscode.window.activeTextEditor?.document;
    if (!doc || !vscode.languages.match(selector, doc)) return this.bar.hide();
    const status = this.statuses.get(doc.uri.toString());
    const labels: Record<string, string> = {
      checking: '$(sync~spin) 检查中', ok: '$(check) 已通过', error: '$(error) 有错误',
    };
    this.bar.text = `MW: ${status ? labels[status.state] ?? '检查未完成' : '未检查'}`;
    this.bar.tooltip = status?.message ?? this.reason;
    this.bar.command = !vscode.workspace.isTrusted ? undefined : this.client?.isRunning() ? check : restart;
    this.bar.show();
  }

  private async check(target?: string | vscode.Uri): Promise<string> {
    const uri = target?.toString() ?? vscode.window.activeTextEditor?.document.uri.toString();
    await this.pending;
    let message: string;
    if (!vscode.workspace.isTrusted || !this.client?.isRunning()) {
      message = `未检查：${this.reason}`;
    } else if (!vscode.workspace.textDocuments.some(d => d.uri.toString() === uri && vscode.languages.match(selector, d))) {
      message = '未检查：请打开一份 Meanwhile 蓝图';
    } else {
      try {
        const result = await this.client.sendRequest(ExecuteCommandRequest.type, { command: check, arguments: [uri] });
        if (typeof result !== 'string') throw new Error('mw-lsp 未返回检查结果');
        void vscode.window.showInformationMessage(result);
        return result;
      } catch (error) {
        message = `检查未完成：${error}`;
      }
    }
    void vscode.window.showWarningMessage(message);
    return message;
  }

  // Serialize configuration, folder, trust and user restarts, including startup.
  restart(configurationChanged = false): Promise<void> {
    // Settings editors may write both lists in quick succession. Coalesce
    // these events instead of shutting down during the initial didOpen burst.
    const id = ++this.restartId;
    const ready = configurationChanged ? new Promise(resolve => setTimeout(resolve, 100)) : undefined;
    this.pending = this.pending.then(async () => {
      await ready;
      if (id !== this.restartId) return;
      await this.stop();
      if (!vscode.workspace.isTrusted) {
        this.reason = '工作区未受信任，仅启用静态功能';
      } else {
        this.reason = '正在启动 mw-lsp';
        this.render();
        try {
          await this.start();
          this.reason = '等待检查结果';
        } catch (error) {
          await this.stop();
          this.reason = `语言服务启动失败：${error}`;
          this.output.appendLine(this.reason);
        }
      }
      this.render();
    });
    return this.pending;
  }

  private async start(): Promise<void> {
    if (process.platform !== 'linux' || process.arch !== 'x64') throw new Error('仅支持 Linux x64 宿主');
    const executable = this.context.asAbsolutePath('bin/mw-lsp');
    await access(executable, constants.X_OK);
    const commit = await readFile(this.context.asAbsolutePath('bin/commit'), 'utf8').catch(() => 'dev');
    this.output.appendLine(`Meanwhile ${this.context.extension.packageJSON.version} (${commit.trim()})`);
    const folders = readFolders();
    const watcher = vscode.workspace.createFileSystemWatcher('**/{*.mw,pack.toml,*.yaml,*.yml,*.json}');
    this.resources.push(watcher);
    const client: Client = new Client('meanwhile', name, async () => {
      const child = spawn(executable, [], { cwd: this.context.extensionPath, stdio: 'pipe' });
      this.child = child;
      await once(child, 'spawn');
      return child;
    }, {
      documentSelector: selector,
      initializationOptions: { folders },
      synchronize: { fileEvents: watcher },
      outputChannel: this.output,
      revealOutputChannelOn: RevealOutputChannelOn.Never,
      markdown: { isTrusted: false, supportHtml: false },
      initializationFailedHandler: () => false,
      errorHandler: {
        error: () => ({ action: ErrorAction.Shutdown }),
        closed: () => ({ action: CloseAction.DoNotRestart }),
      },
      middleware: {
        didChange: e => change(client, e.document),
        workspace: {
          didChangeWatchedFile: async (event, next) => {
            if (dependencyRoot(folders, vscode.Uri.parse(event.uri))) await next(event);
          },
        },
      },
    });
    this.client = client;
    this.resources.push(
      client.onNotification('meanwhile/status', (status: Status) => {
        this.statuses.set(status.uri, status);
        this.render();
      }),
      client.onDidChangeState(({ oldState, newState }) => {
        if (oldState === State.Running && newState === State.Stopped) {
          this.clearSession();
          this.reason = 'mw-lsp 已退出，点击重启语言服务';
          this.render();
        }
      }),
    );
    const timeout = setTimeout(() => this.child?.kill('SIGKILL'), 15000);
    try {
      await client.start();
    } finally {
      clearTimeout(timeout);
    }
    this.output.appendLine(`mw-lsp ${client.initializeResult?.serverInfo?.version ?? 'unknown'}`);
    this.resources.push(syncDependencies(client, folders), watchStandalone(client));
  }

  private clearSession(): void {
    for (const resource of this.resources.splice(0)) resource.dispose();
    this.statuses.clear();
  }

  private async stop(): Promise<void> {
    this.clearSession();
    const client = this.client;
    const child = this.child;
    this.client = undefined;
    this.child = undefined;
    try {
      await client?.dispose();
    } catch (error) {
      this.output.appendLine(`停止 mw-lsp：${error}`);
    }
    // Let the server process shutdown/exit before starting its replacement.
    if (child?.pid && child.exitCode === null && child.signalCode === null) {
      const timeout = setTimeout(() => child.kill('SIGKILL'), 1000);
      await once(child, 'exit').finally(() => clearTimeout(timeout));
    }
  }

  async shutdown(): Promise<void> {
    ++this.restartId;
    await this.pending;
    await this.stop();
  }
}

let service: Service | undefined;

export function activate(context: vscode.ExtensionContext): Promise<void> {
  service = new Service(context);
  return service.restart();
}

export function deactivate(): Promise<void> | undefined {
  return service?.shutdown();
}
