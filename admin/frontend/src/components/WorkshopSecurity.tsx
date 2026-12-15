import { useId, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import type { WorkshopProfile, WorkshopSecurity } from '../types';
import './workshop-security.css';

const badges = {
  unsigned: ['未签名', 'muted'],
  untrusted: ['尚未信任', 'accent'],
  trusted: ['已信任', 'ok'],
  blocked: ['已阻止', 'danger'],
};

export type TrustAction = (packageId: string, issuer: string, basis: string) => void;

function FirstTrust({ packageId, issuer, onTrust }: { packageId: string; issuer: string; onTrust: TrustAction }) {
  const id = useId();
  const [basis, setBasis] = useState('');
  return <details className="workshop-trust">
    <summary>首次信任此签发者</summary>
    <div className="field">
      <small className="casting-warning">绑定立即生效，取消安装不会撤销绑定。请通过独立渠道核对签发者公钥。仅凭首次接触信任（TOFU）有冒名风险。</small>
      <label htmlFor={id}>信任依据</label>
      <div className="toolbar-left">
        <input className="input" id={id} placeholder="填写核对依据，或输入 TOFU" autoComplete="off"
          value={basis} onChange={(e) => setBasis(e.target.value)} />
        <button type="button" className="btn" disabled={!basis.trim()} onClick={() => onTrust(packageId, issuer, basis.trim())}>
          <ShieldCheck size={14} />确认首次信任
        </button>
      </div>
    </div>
  </details>;
}

// A short fingerprint must never be sent in place of the full public key.
export const publicKey = /^ed25519:[A-Za-z0-9_-]{43}$/;

export function InstalledSecurity({ profile, onTrust }: { profile: WorkshopProfile; onTrust?: TrustAction }) {
  const packages = profile.packages?.filter((p) => p.security || p.package_id || p.release_digest);
  if (!packages?.length) return null;
  return <section className="workshop-installed">
    <strong>已安装包 · 签名与信任</strong>
    {packages.map((pkg) => {
      const badge = pkg.security && badges[pkg.security.status];
      return <details key={pkg.id} open={pkg.security?.status === 'blocked'}>
        <summary>
          <span className="mono">{pkg.namespace}/{pkg.id}@{pkg.version} · {pkg.source ?? profile.source}</span>
          {badge && <span className={`badge badge-${badge[1]}`}>{badge[0]}</span>}
        </summary>
        <SecurityDetails pkg={pkg} onTrust={onTrust} installed />
      </details>;
    })}
  </section>;
}

export function SecurityDetails({ pkg, onTrust, installed }: {
  pkg: { package_id?: string; release_digest?: string | null; security?: WorkshopSecurity };
  onTrust?: TrustAction;
  installed?: boolean;
}) {
  const { package_id, release_digest, security } = pkg;
  if (!security && !package_id && !release_digest) return null;
  const badge = security && badges[security.status];
  return <div className="field workshop-security">
    {!installed && badge && <div><span className={`badge badge-${badge[1]}`}>{badge[0]}</span></div>}
    {security?.reason && <small className="casting-warning">{security.reason}</small>}
    {package_id && <small className="mono muted">包 ID {package_id}</small>}
    {release_digest && <small className="mono muted">发行摘要 {release_digest}</small>}
    {security?.pinned && <small className="mono">已绑定 {security.pinned}</small>}
    {security?.signers.map(({ issuer, key_id, authorized }, i) => <div className="field workshop-signer" key={`${issuer}:${key_id}:${i}`}>
      <small>签发者 · {authorized ? '已授权' : '未授权'} <span className="mono">{issuer}</span></small>
      <small>签名公钥 <span className="mono">{key_id}</span></small>
      {onTrust && package_id && security.pinned === null && authorized === true && publicKey.test(issuer) && publicKey.test(key_id) &&
        <FirstTrust packageId={package_id} issuer={issuer} onTrust={onTrust} />}
    </div>)}
    {security?.reviews.map(({ issuer, policy, result, active }, i) => <div className="field workshop-review" key={i}>
      <small>审核 · {result} · {active ? '生效中' : '未生效'} · {policy.id} / {policy.jurisdiction} / {policy.version}</small>
      <small className="mono muted">审核方 {issuer}</small>
    </div>)}
  </div>;
}
