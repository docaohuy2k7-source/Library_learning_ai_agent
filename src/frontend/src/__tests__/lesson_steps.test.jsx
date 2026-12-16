import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ToastProvider } from '../common/ui.jsx';
import LessonPage from '../student/LessonPage.jsx';
import { lectureBlocks, relatedBlock } from '../student/lecture.jsx';
import { CourseProvider, CourseScope } from '../student/state.jsx';

const OV = { course: { id: 'c', title: 'K', library: 'numpy', version: '1', language: 'python', description: '' }, notes: [], lesson0: { id: 'L0', title: 'Bài 0', minutes: 15 },
  chapters: [{ id: 'C1', title: 'Ch', lessons: [{ id: 'L1', title: 'Ma trận', minutes: 10, status: 'available', avg_stars: 0, generated: true }] }],
  environment: {}, materials: [], project: { status: 'locked', title: 'MP', attempts: 0 }, checkpoints: [] };
const LESSON = {
  minutes: 10, verified: true,
  explanation: 'numpy.matrix tạo ma trận hai chiều từ danh sách lồng nhau.\n\nThuộc tính T trả về ma trận chuyển vị, đổi hàng thành cột. T là thuộc tính nên không gọi bằng ngoặc đơn.\n\nPhép nhân * với matrix là nhân ma trận, khác ndarray.',
  code_example: 'import numpy as np\nA = np.matrix([[1, 2], [3, 4]])\nprint(A.T)',
  quiz: [{ q: 'Thuộc tính T của numpy.matrix trả về gì?', options: ['Ma trận chuyển vị', 'Định thức'], type: 'multiple_choice', level: 1 }],
  exercises: [{ title: 'In chuyển vị', level: 1, instructions: 'In A.T', starter_code: '', solution: 'print(A.T)' }] };

function mockFetch() {
  globalThis.fetch = vi.fn(async url => {
    const u = String(url), ok = d => ({ ok: true, status: 200, json: async () => d });
    if (u.startsWith('/api/health')) return ok({ ai: 'llm' });
    if (u === '/api/learner/enrollments') return ok([{ id: 'e1', course: 'K' }]);
    if (u === '/api/learner/enrollments/e1') return ok(OV);
    if (u.endsWith('/lessons/L1/start')) return ok({ kind: 'lesson', lesson: LESSON, generation: {}, exercises_done: [] });
    if (u.endsWith('/lessons/L1/check')) return ok({ correct: false, answer: 'Ma trận chuyển vị', explanation: 'T là chuyển vị.' });
    if (u.endsWith('/lessons/L1/quiz')) return ok({ avg_stars: 1, passed: false, review: [{ index: 0, stars: 1, answer: 'Ma trận chuyển vị', explanation: 'Thuộc tính T là chuyển vị.' }], weak_apis: ['numpy.matrix.T'], unlocked_lessons: [] });
    return ok({});
  });
}
const view = (entry = '/courses/e1/lessons/L1') => render(<ToastProvider><MemoryRouter initialEntries={[entry]}><CourseProvider><Routes><Route path="/courses/:eid" element={<CourseScope />}><Route path="lessons/:lid" element={<LessonPage />} /></Route></Routes></CourseProvider></MemoryRouter></ToastProvider>);
window.scrollTo = () => {};
Element.prototype.scrollIntoView = () => {};
afterEach(() => vi.restoreAllMocks());
const stepBtn = t => [...screen.getByRole('navigation', { name: 'Các phần của bài' }).querySelectorAll('button')].find(b => b.textContent.includes(t));

describe('liên kết câu sai tới bài giảng', () => {
  it('chọn đúng đoạn nói về chuyển vị', () => {
    const b = lectureBlocks(LESSON.explanation, LESSON.code_example);
    expect(b.map(x => x.kind)).toEqual(['text', 'text', 'text', 'code']);
    expect(relatedBlock(b, 'Thuộc tính T của numpy.matrix trả về gì?', 'Ma trận chuyển vị')).toBe('sec-1');
    expect(relatedBlock(b, 'Phép nhân * khác gì giữa matrix và ndarray?')).toBe('sec-2');
  });
});

describe('bài học tách bài giảng / thực hành / luyện tập', () => {
  it('khi làm luyện tập thì không thấy bài giảng; xem lại giữa chừng thì làm lại', async () => {
    mockFetch();
    view();
    await waitFor(() => expect(screen.getByText(/đổi hàng thành cột/)).toBeTruthy());
    expect(stepBtn("Luyện tập")).toBeTruthy();
    fireEvent.click(stepBtn("Luyện tập"));
    expect(screen.queryByText(/đổi hàng thành cột/)).toBeNull();          // bài giảng bị ẩn
    expect(screen.queryByText('In chuyển vị')).toBeNull();                 // bài tập code ở bước riêng
    const opt = screen.getByRole('button', { name: /Định thức/ });
    fireEvent.click(opt);
    expect(opt.getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByText('Đã chọn')).toBeTruthy();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    fireEvent.click(stepBtn("Bài giảng"));
    expect(window.confirm).toHaveBeenCalled();
    fireEvent.click(stepBtn("Luyện tập"));
    expect(screen.queryByText('Đã chọn')).toBeNull();                      // quiz đã làm lại từ đầu
  });

  it('kết quả quiz có nút đưa tới đúng đoạn bài giảng', async () => {
    mockFetch();
    view('/courses/e1/lessons/L1?step=quiz');
    await waitFor(() => expect(screen.getByRole('button', { name: /Định thức/ })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Định thức/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Kiểm tra' }));
    await waitFor(() => screen.getByText('Thử lại'));
    fireEvent.click(screen.getByRole('button', { name: 'Thử lại' }));
    fireEvent.click(screen.getByRole('button', { name: /Định thức/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Kiểm tra' }));
    await waitFor(() => screen.getByText('Xem kết quả'));
    fireEvent.click(screen.getByText('Xem kết quả'));
    const btn = await screen.findByRole('button', { name: 'Xem lại phần này' });
    fireEvent.click(btn);
    await waitFor(() => expect(document.getElementById('sec-1').className).toContain('flash'));
  });
});
