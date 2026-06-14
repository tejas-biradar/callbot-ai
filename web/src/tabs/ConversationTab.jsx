import Transcript from '../components/Transcript.jsx'
import Composer from '../components/Composer.jsx'
import ContextPanel from '../components/ContextPanel.jsx'

export default function ConversationTab({
  session, hcpName, messages, slots, stats, lastTurn, busy, onSend, onStop,
}) {
  return (
    <div className="conv-tab">
      <section className="conv-main">
        <div className="conv-subhead">
          <span className="conv-hcp">{hcpName}</span>
          <span className="conv-spec">{session?.specialty}</span>
          <span className="grow" />
          <span className="conv-note">post-visit debrief · streaming</span>
        </div>
        <Transcript messages={messages} />
        <Composer disabled={busy} onSend={onSend} onStop={onStop} />
      </section>
      <ContextPanel session={session} slots={slots} stats={stats} lastTurn={lastTurn} />
    </div>
  )
}
