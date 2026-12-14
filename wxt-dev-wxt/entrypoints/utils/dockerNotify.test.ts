import { describe, expect, it, vi } from 'vitest';
import { dockerNotify, isDockerBuild } from '@/entrypoints/utils/dockerNotify.ts';

// The Docker image's build stage sets WXT_DOCKER=1 (see docker/Dockerfile).
// Every other build has no notifier beside it, so nothing here may reach for
// one: an extension in a user's browser must not talk to 127.0.0.1.
describe('dockerNotify', () => {
    it('sends nothing from a store build', () => {
        const fetchSpy = vi.fn(() => Promise.reject(new Error('no notifier here')));
        vi.stubGlobal('fetch', fetchSpy);
        try {
            expect(isDockerBuild).toBe(false);
            expect(() => dockerNotify({ type: 'started', message: '4.2.0' })).not.toThrow();
            expect(() => dockerNotify({ type: 'claimed', store: 'Epic', title: 'A game' })).not.toThrow();
            expect(fetchSpy).not.toHaveBeenCalled();
        } finally {
            vi.unstubAllGlobals();
        }
    });
});
