import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ToastProvider } from '../common/ui.jsx';
import LessonPage from '../student/LessonPage.jsx';
import { CourseProvider, CourseScope } from '../student/state.jsx';

const OV = { course: { id: 'c', title: 'K', library: 'pandas', version: '1', language: 'python', description: '' }, notes: [], lesson0: { id: 'L0', title: 'Bài 0', minutes: 15 },
  chapters: [{ id: 'C1', title: 'Ch', lessons: [{ id: 'L1', title: 'Bài một', minutes: 10, status: 'available', avg_stars: 0, generated: false }] }],
  environment: {}, materials: [], project: { status: 'locked', title: 'MP', attempts: 0 }, checkpoints: [] };

function mockFetch(startRes) {
  globalThis.fetch = vi.fn(async (url, opt) => {
    const u = String(url), ok = (d, status = 200) => ({ ok: status < 400, status, json: async () => d });
    if (u.startsWith('/api/health')) return ok({ ai: 'offline' });
    if (u === '/api/learner/enrollments') return ok([{ id: 'e1', course: 'K', library: 'pandas', version: '1' }]);
    if (u === '/api/learner/enrollments/e1') return ok(OV);
    if (u.endsWith('/lessons/L1/start')) return startRes();
    return ok({ error: 'unexpected ' + u }, 404);
  });
}
const view = () => render(<ToastProvider><MemoryRouter initialEntries={['/courses/e1/lessons/L1']}><CourseProvider><Routes><Route path="/courses/:eid" element={<CourseScope />}><Route path="lessons/:lid" element={<LessonPage />} /></Route></Routes></CourseProvider></MemoryRouter></ToastProvider>);
afterEach(() => vi.restoreAllMocks());

describe('học viên mở bài mentor chưa tạo', () => {
  it('thấy thông báo liên hệ mentor và không có nút gọi AI', async () => {
    mockFetch(() => ({ ok: false, status: 409, json: async () => ({ error: 'Bài học chưa được tạo, hãy liên hệ mentor của bạn.', code: 'lesson_not_generated' }) }));
    view();
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain("Lesson haven't been generated, contact your mentor"));
    expect(screen.queryByText(/Soạn lại/)).toBeNull();
    const calls = globalThis.fetch.mock.calls.map(c => String(c[0]));
    expect(calls.some(u => u.includes('regenerate') || u.includes('/generate'))).toBe(false);
  });
});
