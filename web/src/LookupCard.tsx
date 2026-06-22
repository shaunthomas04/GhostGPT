import type {
  ActivityResponse,
  ClearEntry,
  ClearReportResponse,
  CrucibleResponse,
  GambitResponse,
  LookupNotice,
  LookupPayload,
  NightfallResponse,
  PlayerAnalysisResponse,
  PlayerRankingResponse,
  PvPModeResponse,
  ScoutResponse,
  TrialsResponse,
} from "./types";

// ── Formatting helpers ────────────────────────────────────────────────────────

const num = (n: number) => n.toLocaleString();
const pct = (rate: number) => `${Math.round(rate * 100)}%`;

// ── Presentational primitives ─────────────────────────────────────────────────

function Card({ title, tag, children }: { title: string; tag: string; children: React.ReactNode }) {
  return (
    <div className="lookup">
      <div className="lookup-head">
        <span className="lookup-title">{title}</span>
        <span className="lookup-tag">{tag}</span>
      </div>
      <div className="lookup-body">{children}</div>
    </div>
  );
}

function Stat({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="stat">
      <div className="v">{v}</div>
      <div className="k">{k}</div>
    </div>
  );
}

function StatGrid({ children }: { children: React.ReactNode }) {
  return <div className="stat-grid">{children}</div>;
}

function ClearRow({ e }: { e: ClearEntry }) {
  const detail =
    e.full_clear === "verified" && e.fastest_display
      ? `fastest ${e.fastest_display}`
      : e.full_clear === "checkpoint_only"
        ? "checkpoint only"
        : null;
  return (
    <div className="clear-row">
      <span className="clear-name">{e.name}</span>
      <span className="clear-meta">
        <b>{e.clears}</b> clears
        {detail && <em className="clear-detail">{detail}</em>}
      </span>
    </div>
  );
}

// ── Per-kind cards ──────────────────────────────────────────────────────────────

function ScoutCard({ d }: { d: ScoutResponse }) {
  return (
    <Card title={d.activity_name} tag={d.from_fireteam_request ? "Fireteam" : "Roster"}>
      {d.from_fireteam_request && (
        <p className="lookup-note">Bungie's API has no live fireteam — this is your most recent activity.</p>
      )}
      <ol className="roster">
        {d.participants.map((p) => (
          <li key={p.position}>
            <span className="roster-name">{p.bungie_name}</span>
            {p.character_class && <span className="roster-class">{p.character_class}</span>}
          </li>
        ))}
      </ol>
    </Card>
  );
}

function AnalysisCard({ d }: { d: PlayerAnalysisResponse }) {
  return (
    <Card title={d.bungie_name} tag="Profile">
      <div className="badge">{d.rating}</div>
      <StatGrid>
        <Stat k="Raid clears" v={num(d.raid_clears)} />
        <Stat k="Dungeon clears" v={num(d.dungeon_clears)} />
        <Stat k="Activities" v={num(d.total_activities)} />
        {d.pvp_kd != null && <Stat k="PvP K/D" v={d.pvp_kd} />}
        {d.activity && d.activity_clears != null && (
          <Stat k={`${d.activity} clears`} v={num(d.activity_clears)} />
        )}
      </StatGrid>
    </Card>
  );
}

function RankingCard({ d }: { d: PlayerRankingResponse }) {
  return (
    <Card title="Experience ranking" tag={d.activity_name}>
      <ol className="ranking">
        {d.entries.map((e) => (
          <li key={e.rank}>
            <span className="rank-num">{e.rank}</span>
            <span className="rank-name">{e.bungie_name}</span>
            <span className="rank-rating">{e.rating}</span>
            <span className="rank-clears">{num(e.raid_clears)} raids</span>
          </li>
        ))}
      </ol>
    </Card>
  );
}

function ClearReportCard({ d }: { d: ClearReportResponse }) {
  const label = d.activity_kind === "raid" ? "Raid Report" : "Dungeon Report";
  return (
    <Card title={d.bungie_name} tag={label}>
      <StatGrid>
        <Stat k="Total clears" v={num(d.total_clears)} />
        <Stat k={d.activity_kind === "raid" ? "Raids" : "Dungeons"} v={d.entries.length} />
      </StatGrid>
      <div className="clear-list">
        {d.entries.map((e) => (
          <ClearRow key={e.name} e={e} />
        ))}
      </div>
    </Card>
  );
}

function TrialsCard({ d }: { d: TrialsResponse }) {
  return (
    <Card title={d.bungie_name} tag="Trials of Osiris">
      <div className="badge">{d.rating}</div>
      <StatGrid>
        <Stat k="K/D" v={d.kd} />
        <Stat k="Win rate" v={pct(d.win_rate)} />
        <Stat k="Matches" v={num(d.matches)} />
        <Stat k="Wins" v={num(d.wins)} />
        {d.flawless != null && <Stat k="Flawless" v={num(d.flawless)} />}
      </StatGrid>
    </Card>
  );
}

function CrucibleCard({ d }: { d: CrucibleResponse }) {
  return (
    <Card title={d.bungie_name} tag="Crucible · all PvP">
      <StatGrid>
        <Stat k="Guardian kills" v={num(d.guardian_kills)} />
        <Stat k="K/D" v={d.kd} />
        <Stat k="KDA" v={d.kda} />
        <Stat k="Win rate" v={pct(d.win_rate)} />
        <Stat k="Matches" v={num(d.matches)} />
      </StatGrid>
    </Card>
  );
}

function PvPModeCard({ d }: { d: PvPModeResponse }) {
  const label = d.kind === "competitive_report" ? "Competitive" : "Iron Banner";
  return (
    <Card title={d.bungie_name} tag={label}>
      <StatGrid>
        <Stat k="K/D" v={d.kd} />
        <Stat k="KAD" v={d.kda} />
        <Stat k="Win rate" v={pct(d.win_rate)} />
        <Stat k="W / L" v={`${num(d.wins)}-${num(d.losses)}`} />
        <Stat k="Matches" v={num(d.matches)} />
      </StatGrid>
    </Card>
  );
}

function GambitCard({ d }: { d: GambitResponse }) {
  return (
    <Card title={d.bungie_name} tag="Gambit">
      <StatGrid>
        <Stat k="Invasion kills" v={num(d.invasion_kills)} />
        <Stat k="Mob kills" v={num(d.mob_kills)} />
        <Stat k="Motes banked" v={num(d.motes_deposited)} />
        <Stat k="Motes denied" v={num(d.motes_denied)} />
        <Stat k="Primeval dmg" v={num(d.primeval_damage)} />
        <Stat k="Win rate" v={pct(d.win_rate)} />
      </StatGrid>
    </Card>
  );
}

function NightfallCard({ d }: { d: NightfallResponse }) {
  return (
    <Card title={d.bungie_name} tag="Grandmaster">
      <StatGrid>
        <Stat k="GM clears" v={num(d.gm_clears)} />
      </StatGrid>
      {d.top_entries.length > 0 && (
        <div className="clear-list">
          {d.top_entries.slice(0, 5).map((e) => (
            <div key={e.name} className="clear-row">
              <span className="clear-name">{e.name}</span>
              <span className="clear-meta">
                <b>{e.clears}</b> clears
              </span>
            </div>
          ))}
        </div>
      )}
      {d.best_scores.length > 0 && (
        <div className="scores">
          <div className="scores-label">Best Nightfall scores (legacy)</div>
          {d.best_scores.slice(0, 5).map((s) => (
            <div key={s.strike} className="clear-row">
              <span className="clear-name">{s.strike}</span>
              <span className="clear-meta">
                <b>{num(s.score)}</b>
              </span>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function ActivityCard({ d }: { d: ActivityResponse }) {
  const fastest =
    d.full_clear === "verified" && d.fastest_display ? d.fastest_display : "none";
  return (
    <Card title={d.bungie_name} tag={`${d.activity} · ${d.activity_kind}`}>
      <StatGrid>
        <Stat k="Clears" v={num(d.clears)} />
        <Stat k="Fastest full clear" v={fastest} />
      </StatGrid>
      {d.full_clear === "checkpoint_only" && (
        <p className="lookup-note">Completions were checkpoint-only — no full clear on record.</p>
      )}
    </Card>
  );
}

function NoticeCard({ d }: { d: LookupNotice }) {
  return <div className="lookup-notice">{d.summary}</div>;
}

// ── Dispatcher ────────────────────────────────────────────────────────────────

export default function LookupCard({ data }: { data: LookupPayload }) {
  switch (data.kind) {
    case "scout":
      return <ScoutCard d={data} />;
    case "player_analysis":
      return <AnalysisCard d={data} />;
    case "player_ranking":
      return <RankingCard d={data} />;
    case "raid_report":
    case "dungeon_report":
      return <ClearReportCard d={data} />;
    case "trials_report":
      return <TrialsCard d={data} />;
    case "crucible_report":
      return <CrucibleCard d={data} />;
    case "competitive_report":
    case "iron_banner_report":
      return <PvPModeCard d={data} />;
    case "gambit_report":
      return <GambitCard d={data} />;
    case "nightfall_report":
      return <NightfallCard d={data} />;
    case "activity_report":
      return <ActivityCard d={data} />;
    case "notice":
      return <NoticeCard d={data} />;
  }
}
