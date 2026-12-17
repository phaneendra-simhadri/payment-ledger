import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import client from '../api/client'
import BalanceCard from '../components/BalanceCard'
import MoneyForm from '../components/MoneyForm'
import TransactionRow from '../components/TransactionRow'
import { useAuth } from '../context/AuthContext'
import { useWallet } from '../hooks/useWallet'

export default function Dashboard() {
    const { user } = useAuth()
    const { wallet, loading, error, refresh } = useWallet()
    const [recent, setRecent] = useState([])

    const loadRecent = useCallback(async () => {
        if (!wallet) return
        const { data } = await client.get(`/accounts/${wallet.account_id}/transactions`, { params: { page_size: 5 } })
        setRecent(data.items)
    }, [wallet])

    useEffect(() => { loadRecent().catch(() => {}) }, [loadRecent])

    if (loading) return <p className="muted">Loading your wallet…</p>
    if (error) return <div className="error">{error}</div>
    if (!wallet) return <div className="error">No wallet found for this account.</div>

    return (
        <>
            <div className="eyebrow">Overview</div>
            <h1>{user ? `Hi, ${user.name.split(' ')[0]}.` : 'Your wallet.'}</h1>
            <p className="muted">Every movement below is two ledger entries: one debit, one credit.</p>

            <div className="dashboard-grid">
                <BalanceCard wallet={wallet} />
                <div className="panel">
                    <div className="eyebrow">Pay someone</div>
                    <h2>Send money</h2>
                    <p className="muted">Find a person by email, confirm their name, and send.</p>
                    <Link className="primary button-link" to="/send">Open transfer desk</Link>
                </div>
            </div>

            <div className="two-up">
                <MoneyForm kind="deposit" wallet={wallet} onDone={refresh} />
                <MoneyForm kind="withdraw" wallet={wallet} onDone={refresh} />
            </div>

            <div className="section-head">
                <h2>Recent activity</h2>
                <Link className="auth-link" to="/history">See all</Link>
            </div>
            <div className="rows">
                {recent.length
                    ? recent.map((item) => <TransactionRow key={item.transaction_id} item={item} />)
                    : <div className="row empty"><span className="muted">No activity yet. Add money to get started.</span></div>}
            </div>
        </>
    )
}
