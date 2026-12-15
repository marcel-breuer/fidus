export type AIKeyHint = 'serverFallback' | 'configureKey' | 'unavailable' | null;

export function getAIKeyHint(
	allowUserAIKeys: boolean,
	allowServerKeyFallback: boolean,
	hasProviderKey: boolean
): AIKeyHint {
	if (hasProviderKey) return null;
	if (allowServerKeyFallback) return 'serverFallback';
	return allowUserAIKeys ? 'configureKey' : 'unavailable';
}
