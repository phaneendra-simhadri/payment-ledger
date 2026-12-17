import { useCallback, useEffect, useState } from 'react'
import client, { errorMessage } from '../api/client'

/** The signed-in user's INR wallet (every user gets one at sign-up), with a way to reload it. */
export function useWallet() {
    const [wallet, setWallet] = useState(null)
    const [loading, setLoading] = useState(true)
    const [error, setError] = useState('')

    const refresh = useCallback(async () => {
        try {
            const { data } = await client.get('/accounts')
            setWallet(data.find((account) => account.currency === 'INR') ?? data[0] ?? null)
            setError('')
        } catch (err) {
            setError(errorMessage(err, 'Could not load your wallet'))
        } finally {
            setLoading(false)
        }
    }, [])

    useEffect(() => { refresh() }, [refresh])

    return { wallet, loading, error, refresh }
}
