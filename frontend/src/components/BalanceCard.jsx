import { useState } from 'react'
import { formatMoney } from '../money'

export default function BalanceCard({ wallet, inFlight = [] }) {
    const [copied, setCopied] = useState(false)
    const onItsWay = inFlight.reduce((total, payout) => total + Number(payout.amount), 0)

    const copyId = async () => {
        await navigator.clipboard.writeText(wallet.account_id)
        setCopied(true)
        setTimeout(() => setCopied(false), 1500)
    }

    return (
        <div className="panel balance-panel">
            <div>
                <div className="eyebrow">Available balance / {wallet.currency}</div>
                <div className="balance">{formatMoney(wallet.balance, wallet.currency)}</div>
                {inFlight.length > 0 && (
                    <p className="in-flight">
                        <span className="badge pending">On its way</span>
                        {formatMoney(onItsWay, wallet.currency)} to your bank in {inFlight.length} payout{inFlight.length > 1 ? 's' : ''}
                    </p>
                )}
            </div>
            <button className="account-id mono link-button" onClick={copyId} title="Copy wallet id">
                wallet {wallet.account_id} {copied ? '· copied' : ''}
            </button>
        </div>
    )
}
