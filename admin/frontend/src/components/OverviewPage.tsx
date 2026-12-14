import { AlertTriangle, BookOpen, CheckCircle2, Database, Globe, GitBranch, UserCheck, Users } from 'lucide-react';
import type { OverviewData } from '../types';

export type NavSection = 'overview' | 'characters' | 'presets' | 'worlds' | 'stories' | 'saves';

export function OverviewPage({
  data,
  onNavigate,
  onRefresh,
}: {
  data: OverviewData | null;
  onNavigate: (tab: NavSection) => void;
  onRefresh: () => void;
}) {
  if (!data) {
    return <div className="empty-state">正在加载系统总览…</div>;
  }

  const invalidTotal =
    data.invalid.characters.length +
    data.invalid.presets.length +
    data.invalid.worlds.length +
    data.invalid.stories.length;

  const cards = [
    {
      title: '共享人物卡',
      count: data.counts.characters,
      invalid: data.invalid.characters.length,
      icon: Users,
      tab: 'characters' as NavSection,
      desc: 'characters/*.yaml',
    },
    {
      title: '创角预设',
      count: data.counts.presets,
      invalid: data.invalid.presets.length,
      icon: UserCheck,
      tab: 'presets' as NavSection,
      desc: 'presets/*.yaml',
    },
    {
      title: '世界与世界书',
      count: data.counts.worlds,
      invalid: data.invalid.worlds.length,
      icon: Globe,
      tab: 'worlds' as NavSection,
      desc: 'worlds/*/world.yaml, lorebook, scenes',
    },
    {
      title: '故事线配置',
      count: data.counts.stories,
      invalid: data.invalid.stories.length,
      icon: BookOpen,
      tab: 'stories' as NavSection,
      desc: 'stories/*.yaml',
    },
    {
      title: '存档数据库',
      count: data.counts.saves,
      invalid: 0,
      icon: Database,
      tab: 'saves' as NavSection,
      desc: 'saves/*.sqlite',
    },
  ];

  return (
    <div className="main-pane">
      <div className="page-container">
        <div className="toolbar">
          <div className="toolbar-left">
            <h2 style={{ margin: 0, fontSize: 18 }}>工作区数据总览</h2>
            <span className="badge badge-info">types v{data.schemas.types_version}</span>
            {data.active_slot ? (
              <span className="badge badge-accent">
                <GitBranch size={12} /> 当前存档：{data.active_slot}
              </span>
            ) : (
              <span className="badge badge-muted">尚未选中当前存档</span>
            )}
          </div>
          <div className="toolbar-right">
            <button type="button" className="btn" onClick={onRefresh}>
              刷新状态
            </button>
          </div>
        </div>

        <div className="grid-3">
          {cards.map((item) => {
            const Icon = item.icon;
            return (
              <div
                key={item.tab}
                className="card"
                style={{ cursor: 'pointer', display: 'flex', flexDirection: 'column', gap: 10 }}
                onClick={() => onNavigate(item.tab)}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
                    <Icon size={17} color="var(--accent)" />
                    {item.title}
                  </span>
                  {item.invalid > 0 ? (
                    <span className="badge badge-danger">{item.invalid} 项待修复</span>
                  ) : (
                    <span className="badge badge-ok">正常</span>
                  )}
                </div>
                <div style={{ fontSize: 28, fontWeight: 700 }}>{item.count}</div>
                <div className="muted mono" style={{ fontSize: 12 }}>
                  {item.desc}
                </div>
              </div>
            );
          })}
        </div>

        <div className="card">
          <div className="card-title">
            <span>配置健康检查</span>
            {invalidTotal === 0 ? (
              <span className="badge badge-ok">
                <CheckCircle2 size={12} /> 全部配置有效
              </span>
            ) : (
              <span className="badge badge-warn">
                <AlertTriangle size={12} /> 共 {invalidTotal} 项存在校验提示
              </span>
            )}
          </div>
          {invalidTotal === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              所有人物卡、预设、世界、世界书、场景地图及故事线均已通过引擎 Pydantic 与结构校验。
            </p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {data.invalid.characters.length > 0 && (
                <div className="alert alert-error">
                  <strong>人物卡待修复：</strong> {data.invalid.characters.join(', ')}
                </div>
              )}
              {data.invalid.presets.length > 0 && (
                <div className="alert alert-error">
                  <strong>创角预设待修复：</strong> {data.invalid.presets.join(', ')}
                </div>
              )}
              {data.invalid.worlds.length > 0 && (
                <div className="alert alert-error">
                  <strong>世界文件待修复：</strong> {data.invalid.worlds.join(', ')}
                </div>
              )}
              {data.invalid.stories.length > 0 && (
                <div className="alert alert-error">
                  <strong>故事配置待修复：</strong> {data.invalid.stories.join(', ')}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
