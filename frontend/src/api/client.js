import axios from 'axios'

const TOKEN_KEY = 'ledger_token'

export const tokenStore = {
    get: () => sessionStorage.getItem(TOKEN_KEY),
    set: (token) => sessionStorage.setItem(TOKEN_KEY, token),
    clear: () => sessionStorage.removeItem(TOKEN_KEY),
}

const client = axios.create({
    baseURL: import.meta.env.VITE_API_BASE_URL || '/api/v1',
    timeout: 15000,
})

client.interceptors.request.use((config) => {
    const token = tokenStore.get()
    if (token) config.headers.Authorization = `Bearer ${token}`
    return config
})

// An expired or revoked token: drop it and go back to the sign-in page.
client.interceptors.response.use(
    (response) => response,
    (error) => {
        if (error.response?.status === 401 && tokenStore.get()) {
            tokenStore.clear()
            window.location.assign('/login')
        }
        return Promise.reject(error)
    },
)

/** The API's error message, or a sensible fallback. */
export function errorMessage(error, fallback = 'Something went wrong') {
    if (!error.response) return 'Could not reach the server. Check your connection and try again.'
    return error.response.data?.message || fallback
}

/** True when the request may or may not have reached the server, so retrying with the same key is the safe move. */
export function isUncertain(error) {
    return !error.response || error.response.status >= 500
}

/** POST a money movement with an idempotency key. Returns { data, replayed }. */
export async function postMoney(path, body, idempotencyKey) {
    const response = await client.post(path, body, { headers: { 'Idempotency-Key': idempotencyKey } })
    return { data: response.data, replayed: response.headers['idempotent-replayed'] === 'true' }
}

export default client
