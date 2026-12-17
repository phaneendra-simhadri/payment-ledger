import { useEffect, useState } from 'react'
import client, { errorMessage } from '../api/client'
import TransactionRow from '../components/TransactionRow'
import { useWallet } from '../hooks/useWallet'

const PAGE_SIZE = 20

export default function History() {
    const { wallet, loading } = useWallet()
    const [page, setPage] = useState(1)
    const [data, setData] = useState({ items: [], total: 0 })
    const [error, setError] = useState('')

    useEffect(() => {
        if (!wallet) return
        client
            .get(`/accounts/${wallet.account_id}/transactions`, { params: { page, page_size: PAGE_SIZE } })
            .then(({ data }) => setData(data))
            .catch((err) => setError(errorMessage(err, 'Could not load history')))
    }, [wallet, page])

    if (loading || !wallet) return <p className="muted">Loading…</p>
    const pages = Math.max(1, Math.ceil(data.total / PAGE_SIZE))

    return (
        <>
            <div className="section-head">
                <div>
                    <div className="eyebrow">Ledger / history</div>
                    <h1>Every entry accounted for.</h1>
                </div>
                <span className="account-chip">{data.total} entries</span>
            </div>
            {error && <div className="error">{error}</div>}
            <div className="rows">
                {data.items.length
                    ? data.items.map((item) => <TransactionRow key={item.transaction_id} item={item} />)
                    : <div className="row empty"><span className="muted">No transactions yet.</span></div>}
            </div>
            <div className="pagination">
                <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
                <span className="mono">page {page} of {pages}</span>
                <button className="secondary" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
            </div>
        </>
    )
}
