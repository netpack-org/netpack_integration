import React, { useEffect, useState } from 'react'
import { Navigate, useNavigate } from '@tanstack/react-router'
import { getToken, isAuthenticated } from '@/lib/auth'

interface ProtectedRouteProps {
  children: React.ReactNode
}

export default function ProtectedRoute({ children }: ProtectedRouteProps) {
  const navigate = useNavigate()
  const path = window.location.pathname
  const token = getToken()

  const [loading, setLoading] = useState(true)
  const [authenticated, setAuthenticated] = useState(false)

  useEffect(() => {
    const checkAuth = async () => {
      const isAuth = await isAuthenticated()
      setAuthenticated(isAuth)
      setLoading(false)
    }

    checkAuth()
  }, [])

  useEffect(() => {
    // Wait for async auth check to finish before redirecting
    if (loading) return

    // If not authenticated (no token), redirect to the staff sign-in page
    if (!token) {
      navigate({ to: '/sign-in' })
      return
    }
  }, [path, token, navigate])

  if (loading) {
    return (
      <div className='flex h-screen items-center justify-center'>
        Loading...
      </div>
    )
  }

  if (!authenticated) {
    return <Navigate to='/sign-in' />
  }

  return <>{children}</>
}
