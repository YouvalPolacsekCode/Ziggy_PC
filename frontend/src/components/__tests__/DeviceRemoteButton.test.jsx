import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DeviceRemote } from '../device/DeviceRemote'
import { callHaService } from '../../lib/api'

vi.mock('../../lib/api', async (importOriginal) => ({
  ...(await importOriginal()),
  callHaService: vi.fn(),
}))

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('button remote', () => {
  it.each(['button', 'input_button'])('presses a native %s', async (domain) => {
    const entity_id = domain + '.gate'
    render(<DeviceRemote entity={{ domain, entity_id }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Press' }))
    await waitFor(() => expect(callHaService).toHaveBeenCalledWith(domain, 'press', { entity_id }))
  })

  it('sends one on command to an explicitly configured self-releasing switch', async () => {
    let acknowledge
    callHaService.mockReturnValueOnce(new Promise(resolve => { acknowledge = resolve }))
    const entity = { domain: 'switch', entity_id: 'switch.gate', state: 'off' }
    render(<DeviceRemote entity={entity} cardKind="button" />)
    const button = screen.getByRole('button', { name: 'Press' })
    fireEvent.click(button)
    fireEvent.click(button)
    expect(callHaService).toHaveBeenCalledTimes(1)
    expect(callHaService).toHaveBeenCalledWith('switch', 'turn_on', { entity_id: entity.entity_id })
    acknowledge()
    await waitFor(() => expect(button.disabled).toBe(false))
  })

  it('keeps toggle controls for a standard switch', () => {
    const entity = { domain: 'switch', entity_id: 'switch.pump', state: 'off' }
    render(<DeviceRemote entity={entity} />)
    expect(screen.queryByRole('button', { name: 'Press' })).toBeNull()
    expect(screen.getByRole('button')).toBeTruthy()
  })
})
