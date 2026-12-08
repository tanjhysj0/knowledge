import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import Layout from './components/Layout'
import NovelListPage from './pages/NovelListPage'
import ChatPage from './pages/ChatPage'
import SettingsPage from './pages/SettingsPage'
import AdminLayout from './pages/AdminLayout'
import AdminNovelListPage from './pages/AdminNovelListPage'
import NovelEditorPage from './pages/NovelEditorPage'
import './index.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        {/* 管理端使用独立布局；小说、LLM、词嵌入与重排配置各有独立路由。 */}
        <Route path="/admin" element={<AdminLayout />}>
          <Route index element={<AdminNovelListPage />} />
          <Route path="novels/new" element={<NovelEditorPage />} />
          <Route path="novels/:id" element={<NovelEditorPage />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="embeddings" element={<SettingsPage kind="embedding" />} />
          <Route path="rerank" element={<SettingsPage kind="rerank" />} />
        </Route>
        <Route
          path="*"
          element={
            <Layout>
              <Routes>
                <Route path="/" element={<NovelListPage />} />
                <Route path="/chat" element={<ChatPage />} />
                <Route path="/settings" element={<SettingsPage />} />
              </Routes>
            </Layout>
          }
        />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)
