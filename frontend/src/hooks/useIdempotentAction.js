import { useCallback, useRef, useState } from 'react'
import { v4 as uuid } from 'uuid'
import { isUncertain } from '../api/client'

/**
 * Runs a money request with an idempotency key, following the protocol a careful client uses:
 *
 *  - a new key is created for each new operation;
 *  - if the outcome is unknown (network error, timeout, 5xx), the key is KEPT, so pressing the
 *    button again retries the same operation and the server cannot apply it twice;
 *  - once the server has given a definite answer (success or a 4xx), the key is dropped.
 *
 * Call `reset()` when the user edits the form: an edited request is a new operation.
 */
export function useIdempotentAction() {
    const keyRef = useRef(null)
    const [busy, setBusy] = useState(false)
    const [retrying, setRetrying] = useState(false)

    const run = useCallback(async (action) => {
        if (!keyRef.current) keyRef.current = uuid()
        setBusy(true)
        try {
            const result = await action(keyRef.current)
            keyRef.current = null
            setRetrying(false)
            return result
        } catch (error) {
            const keep = isUncertain(error)
            if (!keep) keyRef.current = null
            setRetrying(keep)
            throw error
        } finally {
            setBusy(false)
        }
    }, [])

    const reset = useCallback(() => {
        keyRef.current = null
        setRetrying(false)
    }, [])

    return { run, reset, busy, retrying }
}
