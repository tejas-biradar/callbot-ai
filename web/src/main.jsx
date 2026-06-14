import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App.jsx'
import './styles.css'
import { applyTheme } from './theme.js'

// write the branding skin tokens onto :root before first paint (restore saved mode)
applyTheme(localStorage.getItem('cb-theme') || 'dark')

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
