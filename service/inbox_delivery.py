"""A completed run is a read of its addressed sources, including queued merges."""

# Keep the structural associations in one place. A body can quote another message ID.
_SOURCES = """
    SELECT id AS run_id, message_id, target_agent, status, finished_at, requested_at FROM dispatch_runs
    UNION ALL
    SELECT r.id, i.message_id, r.target_agent, r.status, r.finished_at, r.requested_at
    FROM dispatch_run_items i JOIN dispatch_runs r ON r.id = i.run_id
"""
_RECEIPTS = """
    INSERT INTO read_receipts(message_id, agent_id, read_at)
    SELECT m.id, d.target_agent, COALESCE(NULLIF(d.finished_at, ''), d.requested_at)
    -- Keep run items before messages: looking up a run must not walk its recipient's whole inbox.
    FROM delivery_sources d CROSS JOIN messages m ON m.id = d.message_id AND m.to_agent = d.target_agent
    WHERE d.status = 'completed' {scope}
    ON CONFLICT(message_id, agent_id) DO NOTHING
"""


async def install_delivery_receipts(db) -> int:
    """Install the completion rule and repair old gaps in the same transaction.

    The trigger is the migration marker. Reapplying the backfill every startup would undo
    an explicit Mark unread after completion. Claims and their release still own their receipts.
    """
    await db.execute('CREATE INDEX IF NOT EXISTS idx_dispatch_items_run ON dispatch_run_items(run_id)')
    await db.execute(f'CREATE VIEW IF NOT EXISTS delivery_sources AS {_SOURCES}')
    await db.execute("""
        CREATE VIEW IF NOT EXISTS failed_deliveries AS
        SELECT DISTINCT m.id AS message_id, m.to_agent AS agent_id
        FROM delivery_sources f JOIN messages m ON m.id = f.message_id AND m.to_agent = f.target_agent
        WHERE f.status = 'failed' AND NOT EXISTS (
            SELECT 1 FROM delivery_sources s
            WHERE s.message_id = m.id AND s.target_agent = m.to_agent
              AND s.status IN ('completed', 'queued', 'claimed', 'running')
        )
    """)
    installed = await (await db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='receipt_on_completed_update'"
    )).fetchone()
    if installed:
        return 0
    # Every completion writer, including reply linking, settles the receipt before commit.
    written = await db.execute(_RECEIPTS.format(scope=''))
    for event, when in [('insert', 'INSERT'), ('update', 'UPDATE OF status')]:
        transition = "AND OLD.status <> 'completed'" if event == 'update' else ''
        await db.execute(f"""
            CREATE TRIGGER IF NOT EXISTS receipt_on_completed_{event} AFTER {when} ON dispatch_runs
            WHEN NEW.status = 'completed' {transition}
            BEGIN
                {_RECEIPTS.format(scope='AND d.run_id = NEW.id')};
            END
        """)
    return written.rowcount
