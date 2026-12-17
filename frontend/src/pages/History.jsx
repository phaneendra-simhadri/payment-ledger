import { useCallback, useEffect, useState } from 'react'
import client, { errorMessage } from '../api/client'
import TransactionRow from '../components/TransactionRow'
import { useWallet } from '../hooks/useWallet'

const PAGE_SIZE = 20

/**
 * The full statement. Pages are fetched with the cursor the API returns, so entries that
 * arrive while you scroll never make an older entry appear twice or disappear.
 */
export default function History() {
    const { wallet, loading } = useWallet()
    const [items, setItems] = useState([])
    const [cursor, setCursor] = useState(null)
    const [done, setDone] = useState(false)
    const [busy, setBusy] = useState(false)
    const [error, setError] = useState('')

    const load = useCallback(async (from) => {
        setBusy(true)
        try {
            const params = { limit: PAGE_SIZE, ...(from ? { cursor: from } : {}) }
            const { data } = await client.get(`/accounts/${wallet.account_id}/transactions`, { params })
            setItems((previous) => (from ? [...previous, ...data.items] : data.items))
            setCursor(data.next_cursor)
            setDone(data.next_cursor === null)
            setError('')
        } catch (err) {
            setError(errorMessage(err, 'Could not load history'))
        } finally {
            setBusy(false)
        }
    }, [wallet])

    useEffect(() => { if (wallet) load(null) }, [wallet, load])

    if (loading || !wallet) return <p className="muted">Loading…</p>

    return (
        <>
            <div className="section-head">
                <div>
                    <div className="eyebrow">Ledger / statement</div>
                    <h1>Every entry accounted for.</h1>
                </div>
                <span className="account-chip">{items.length}{done ? '' : '+'} entries</span>
            </div>
            <p className="muted">Newest first. "bal" is your balance right after each entry, like a bank statement.</p>
            {error && <div className="error">{error}</div>}
            <div className="rows">
                {items.length
                    ? items.map((item) => <TransactionRow key={item.transaction_id} item={item} />)
                    : !busy && <div className="row empty"><span className="muted">No transactions yet.</span></div>}
            </div>
            <div className="pagination">
                {done
                    ? <span className="muted">{items.length ? 'That is everything.' : ''}</span>
                    : <button className="secondary" disabled={busy} onClick={() => load(cursor)}>{busy ? 'Loading…' : 'Load older entries'}</button>}
            </div>
        </>
    )
}
