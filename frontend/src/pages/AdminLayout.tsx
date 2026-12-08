/**
 * 管理端独立布局（不套用全局 Layout）：左侧菜单 + 右侧 Outlet。
 *
 * 「小说管理」匹配 /admin 及 /admin/novels/*；LLM、词嵌入与重排设置分别
 * 使用独立路由，菜单高亮随当前路由变化。
 */
import { Link, Outlet, useLocation } from 'react-router-dom';

function menuClass(active: boolean): string {
  return `admin-menu-item ${active ? 'active' : ''}`;
}

/** 管理端布局：左侧菜单（小说管理 / LLM 设置 / 词嵌入设置）+ 右侧路由出口。 */
export default function AdminLayout() {
  const { pathname } = useLocation();
  const novelsActive = pathname === '/admin' || pathname.startsWith('/admin/novels');
  const settingsActive = pathname.startsWith('/admin/settings');
  const embeddingsActive = pathname.startsWith('/admin/embeddings');
  const rerankActive = pathname.startsWith('/admin/rerank');

  return (
    <div className="admin-layout">
      <aside className="admin-sidebar">
        <div className="admin-brand">DocQA 管理端</div>
        <nav className="admin-menu">
          <Link to="/admin" className={menuClass(novelsActive)}>
            小说管理
          </Link>
          <Link to="/admin/settings" className={menuClass(settingsActive)}>
            LLM 设置
          </Link>
          <Link to="/admin/embeddings" className={menuClass(embeddingsActive)}>
            词嵌入设置
          </Link>
          <Link to="/admin/rerank" className={menuClass(rerankActive)}>
            重排模型设置
          </Link>
        </nav>
      </aside>
      <main className="admin-content">
        <Outlet />
      </main>
    </div>
  );
}
