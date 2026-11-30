import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import UiPagination from '../components/ui/UiPagination.vue'
import AuditView from './AuditView.vue'

const { listAuditActivity, listAccounts } = vi.hoisted(() => ({
  listAuditActivity: vi.fn(),
  listAccounts: vi.fn().mockResolvedValue({ items: [] }),
}))
vi.mock('../api/client', () => ({
  ApiError: class extends Error {},
  listAuditActivity,
  listAccounts,
}))

function response(action: string) {
  return {
    items: [{ id: action, action, created_at: '2026-11-30T00:00:00Z', entity_type: 'session' }],
    pagination: { total: 60 },
  }
}

it.each(['success', 'error'] as const)(
  'ignores an older page that resolves with %s late',
  async (outcome) => {
    let oldResolve!: (value: ReturnType<typeof response>) => void
    let oldReject!: (reason: unknown) => void
    listAuditActivity.mockReset()
    listAuditActivity
      .mockResolvedValueOnce(response('initial page'))
      .mockImplementationOnce(
        () =>
          new Promise((resolve, reject) => {
            oldResolve = resolve
            oldReject = reject
          }),
      )
      .mockResolvedValueOnce(response('newest page'))
    const wrapper = mount(AuditView)
    try {
      await flushPromises()
      const pagination = wrapper.getComponent(UiPagination)
      pagination.vm.$emit('update:page', 2)
      await flushPromises()
      // Explicit component emit models a second intent already queued.
      pagination.vm.$emit('update:page', 3)
      await flushPromises()
      expect(wrapper.get('[data-testid="audit-row"]').text()).toContain('newest page')
      if (outcome === 'success') oldResolve(response('stale page'))
      else oldReject(new Error('stale failure'))
      await flushPromises()
      expect(wrapper.get('[data-testid="audit-row"]').text()).toContain('newest page')
      expect(wrapper.find('[role="alert"]').exists()).toBe(false)
      expect(listAuditActivity.mock.calls.map(([params]) => params.offset)).toEqual([0, 20, 40])
    } finally {
      wrapper.unmount()
    }
  },
)

it('does not display previous audit rows, details or counts under a new failed filter', async () => {
  listAuditActivity.mockReset()
  let fail!: (reason: Error) => void
  listAuditActivity
    .mockResolvedValueOnce({
      ...response('fixture.old_action'),
      items: [
        {
          ...response('fixture.old_action').items[0],
          after_state: { note: 'synthetic prior detail' },
        },
      ],
    })
    .mockReturnValueOnce(new Promise((_resolve, reject) => (fail = reject)))
    .mockResolvedValueOnce(response('fixture.new_action'))
  const wrapper = mount(AuditView)
  try {
    await flushPromises()
    await wrapper.get('[data-testid="audit-row"] button').trigger('click')
    expect(wrapper.text()).toContain('synthetic prior detail')
    await wrapper.get('[data-testid="audit-action"]').setValue('  fixture.new_action  ')
    await wrapper.get('[data-testid="audit-entity"]').setValue('session')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()
    expect(wrapper.text()).not.toContain('fixture.old_action')
    expect(wrapper.text()).not.toContain('synthetic prior detail')
    expect(wrapper.find('[data-testid="audit-total"]').exists()).toBe(false)
    fail(new Error('fixture unavailable'))
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Audit belum dapat dimuat')
    expect(wrapper.find('[data-testid="audit-row"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('Tidak ada peristiwa audit')
    await wrapper.get('[data-testid="retry-audit-list"]').trigger('click')
    await flushPromises()
    const queries = listAuditActivity.mock.calls.map(([query]) => query)
    expect(queries[2]).toEqual(queries[1])
    expect(queries[2]).toMatchObject({
      action: 'fixture.new_action',
      entity_type: 'session',
      offset: 0,
    })
    expect(wrapper.get('[data-testid="audit-row"]').text()).toContain('fixture.new_action')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})

it('refreshes the failed audit page rather than reverting to the last successful page', async () => {
  listAuditActivity.mockReset()
  listAuditActivity
    .mockResolvedValueOnce(response('first page'))
    .mockRejectedValueOnce(new Error('temporary page failure'))
    .mockResolvedValueOnce(response('second page'))
  const wrapper = mount(AuditView)
  try {
    await flushPromises()
    wrapper.getComponent(UiPagination).vm.$emit('update:page', 2)
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Audit belum dapat dimuat')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Muat ulang')!
      .trigger('click')
    await flushPromises()
    expect(listAuditActivity.mock.calls.map(([query]) => query.offset)).toEqual([0, 20, 20])
    expect(wrapper.get('[data-testid="audit-row"]').text()).toContain('second page')
    expect(wrapper.text()).toContain('Halaman 2 dari 3')
  } finally {
    wrapper.unmount()
  }
})

it('displays literal account name and email, and shows an unknown historical actor ID once', async () => {
  listAccounts.mockResolvedValueOnce({
    items: [{ id: 'actor-known', full_name: 'Rani · Lab IPA', email: 'rani@example.test' }],
  })
  listAuditActivity.mockReset().mockResolvedValueOnce({
    items: [
      { ...response('fixture.known').items[0], actor_user_id: 'actor-known' },
      { ...response('fixture.unknown').items[0], actor_user_id: 'actor-archived' },
    ],
    pagination: { total: 2 },
  })
  const wrapper = mount(AuditView)
  try {
    await flushPromises()
    const [known, unknown] = wrapper.findAll('[data-testid="audit-row"]')
    expect(known.get('strong').text()).toBe('Rani · Lab IPA')
    expect(known.get('.st-table__sub, .st-table__muted').text()).toBe('rani@example.test')
    expect(unknown.get('strong').text()).toBe('actor-archived')
    expect(unknown.text().match(/actor-archived/g)).toHaveLength(1)
  } finally {
    wrapper.unmount()
  }
})
