import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import client, { tokenStore } from '../api/client'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
    const [token, setToken] = useState(tokenStore.get())
    const [user, setUser] = useState(null)

    useEffect(() => {
        if (!token) return
        client.get('/auth/me').then(({ data }) => setUser(data)).catch(() => {})
    }, [token])

    const login = useCallback(async (email, password) => {
        const { data } = await client.post('/auth/login', { email, password })
        tokenStore.set(data.access_token)
        setToken(data.access_token)
    }, [])

    const register = useCallback((payload) => client.post('/auth/register', payload), [])

    const logout = useCallback(() => {
        tokenStore.clear()
        setToken(null)
        setUser(null)
    }, [])

    return (
        <AuthContext.Provider value={{ token, user, login, register, logout }}>
            {children}
        </AuthContext.Provider>
    )
}

export const useAuth = () => useContext(AuthContext)
