import * as path from 'node:path';
import * as vscode from 'vscode';
import {
  DidChangeTextDocumentNotification, DidCloseTextDocumentNotification,
  DidOpenTextDocumentNotification, DidSaveTextDocumentNotification, LanguageClient,
} from 'vscode-languageclient/node';
import { candidate, contained, folder, Folder } from './folders';

export const language = 'meanwhile-mw';
export const selector = ['file', 'untitled'].map(scheme => ({ scheme, language }));

export function readFolders(): Folder[] {
  return (vscode.workspace.workspaceFolders ?? []).filter(f => f.uri.scheme === 'file').map(f => {
    const config = vscode.workspace.getConfiguration('meanwhile', f.uri);
    return folder(f.uri.toString(), config.get('packRoots'), config.get('dependencyFiles'));
  });
}

// getWorkspaceFolder chooses the deepest root. Never import a nested folder's
// buffers or file events using the enclosing folder's configuration.
export function dependencyRoot(folders: Folder[], uri: vscode.Uri): string | undefined {
  if (uri.scheme !== 'file') return;
  const root = vscode.workspace.getWorkspaceFolder(uri)?.uri;
  if (!root) return;
  const config = folders.find(f => f.uri === root.toString());
  if (config && candidate(config, path.relative(root.fsPath, uri.fsPath))) return root.fsPath;
}

// Full sync is already debounced by mw-lsp. Do not add the client's 250 ms
// Full-change delay, or a quick F12/check could race a dependency edit.
export function change(client: LanguageClient, doc: vscode.TextDocument): Promise<void> {
  return client.sendNotification(DidChangeTextDocumentNotification.type,
    client.code2ProtocolConverter.asChangeTextDocumentParams(doc));
}

// Keep the LSP document selector MW-only: YAML/JSON are overlays, never
// targets for our completion, hover, signature, symbol or definition providers.
export function syncDependencies(client: LanguageClient, folders: Folder[]): vscode.Disposable {
  const open = new Set<vscode.TextDocument>();
  const converter = client.code2ProtocolConverter;
  function send(promise: Promise<void>) {
    promise.catch(error => client.error('同步蓝图依赖失败', error));
  }
  function opened(doc: vscode.TextDocument) {
    if (doc.languageId === language || !/\.(yaml|yml|json)$/.test(doc.uri.path)) return;
    const root = dependencyRoot(folders, doc.uri);
    if (!root || !contained(root, doc.uri.fsPath)) return;
    open.add(doc);
    send(client.sendNotification(DidOpenTextDocumentNotification.type, converter.asOpenTextDocumentParams(doc)));
  }
  vscode.workspace.textDocuments.forEach(opened);
  return vscode.Disposable.from(
    vscode.workspace.onDidOpenTextDocument(opened),
    vscode.workspace.onDidChangeTextDocument(e => {
      if (open.has(e.document) && e.contentChanges.length) send(change(client, e.document));
    }),
    vscode.workspace.onDidSaveTextDocument(doc => {
      if (open.has(doc)) send(client.sendNotification(DidSaveTextDocumentNotification.type,
        converter.asSaveTextDocumentParams(doc, false)));
    }),
    vscode.workspace.onDidCloseTextDocument(doc => {
      if (open.delete(doc)) send(client.sendNotification(DidCloseTextDocumentNotification.type,
        converter.asCloseTextDocumentParams(doc)));
    }),
  );
}
