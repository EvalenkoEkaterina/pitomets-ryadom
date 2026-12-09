import { HashRouter, Route, Routes } from 'react-router-dom'
import HomePage from './pages/HomePage'
import CatalogPage from './pages/CatalogPage'
import './styles/style.css'
import PetPage from './pages/PetPage'
import PublishPage from './pages/PublishPage'
import AuthPage from './pages/AuthPage'
import NotificationsPage from './pages/NotificationsPage'
import { useAuth } from './auth/useAuth'
import MyPetsPage from './pages/MyPetsPage'
import AccountRequired from './components/AccountRequired'

function App() {
  const auth = useAuth()

  return (
    <HashRouter>
      <Routes>
        <Route path="/notifications" element={<NotificationsPage />} />
        <Route
          path="/publish/lost"
          element={<PublishPage reportType="lost" />}
        />

        <Route
          path="/publish/found"
          element={<PublishPage reportType="found" />}
        />
        <Route path="/pets/:id" element={<PetPage />} />
        <Route path="/my-pets" element={<AccountRequired auth={auth}><MyPetsPage /></AccountRequired>} />
        <Route path="/my-pets/:id" element={<AccountRequired auth={auth}><PetPage owner /></AccountRequired>} />
        <Route path="/" element={<HomePage isSignedIn={Boolean(auth.user)} />} />
        <Route path="/pets" element={<CatalogPage />} />
        <Route
          path="/login"
          element={<AuthPage key="login" mode="login" {...auth} />}
        />

        <Route
          path="/register"
          element={<AuthPage key="register" mode="register" {...auth} />}
        />
      </Routes>
    </HashRouter>
  )
}

export default App
