"""
Context Resolver for managing remote contexts.

.. module:: context_resolver
  :synopsis: Creates a ContextResolver

.. moduleauthor:: Dave Longley
.. moduleauthor:: Gregg Kellogg <gregg@greggkellogg.net>
"""

from frozendict import frozendict

from c14n.Canonicalize import canonicalize
from pyld import iri_resolver, jsonld

from .resolved_context import ResolvedContext

MAX_CONTEXT_URLS = 10


class ContextResolver:
    """
    Resolves and caches remote contexts.
    """

    def __init__(self, shared_cache, document_loader):
        """
        Creates a ContextResolver.
        """
        self._shared_cache = shared_cache
        self._document_loader = document_loader
        self._local_cache = {}

    def resolve(self, active_ctx, context, base, cycles=None):
        """
        Resolve a context.

        :param active_ctx: the current active context.
        :param context: the context to resolve.
        :param base: the absolute URL to use for making url absolute.
        :param cycles: the maximum number of times to recusively fetch contexts.
          (default MAX_CONTEXT_URLS).
        """
        if cycles is None:
            cycles = MAX_CONTEXT_URLS
        
        if cycles < 0:
            raise jsonld.JsonLdError(
                'Maximum context URLs reached',
                jsonld.JsonLdError.CYCLIC_CONTEXT,
                {'context': context}
            )
        
        # If context is None or empty, return active context
        if context is None:
            return active_ctx
        
        if isinstance(context, list):
            if len(context) == 0:
                return active_ctx
        
        # If context is a string (URL), resolve it remotely
        if isinstance(context, str):
            return self._resolve_remote_context(active_ctx, context, base, cycles)
        
        # If context is a dict, resolve any internal @context URLs and process
        if isinstance(context, dict):
            # Resolve any relative @context URLs in the context
            resolved = self._resolve_context_urls(context, base)
            # Process the context and return new active context
            return jsonld.process_context(active_ctx, resolved, base)
        
        # If context is a list, resolve each context in order
        if isinstance(context, list):
            result = active_ctx
            for ctx in context:
                result = self.resolve(result, ctx, base, cycles - 1)
            return result
        
        return active_ctx

    def _get(self, key):
        """Get a cached context by key."""
        # Check local cache first
        if key in self._local_cache:
            return self._local_cache[key]
        
        # Check shared cache
        if self._shared_cache is not None and key in self._shared_cache:
            return self._shared_cache[key]
        
        return None

    def _cache_resolved_context(self, key, resolved, tag):
        """Cache a resolved context."""
        # Store in local cache
        self._local_cache[key] = resolved
        
        # Store in shared cache if available
        if self._shared_cache is not None:
            self._shared_cache[key] = resolved

    def _resolve_remote_context(self, active_ctx, url, base, cycles):
        """Resolve a remote context from a URL."""
        # Make URL absolute using base
        url = iri_resolver.resolve(url, base)
        
        # Check cache first
        cached = self._get(url)
        if cached is not None:
            return jsonld.process_context(active_ctx, cached, url)
        
        # Fetch the remote context
        remote_ctx = self._fetch_context(active_ctx, url, cycles)
        
        # Cache the resolved context
        self._cache_resolved_context(url, remote_ctx, None)
        
        # Process and return the new active context
        return jsonld.process_context(active_ctx, remote_ctx, url)

    def _fetch_context(self, active_ctx, url, cycles):
        """Fetch a context from a URL."""
        # Use document loader to fetch the context
        try:
            result = self._document_loader(url)
            # Handle different response formats
            if isinstance(result, dict):
                if '@context' in result:
                    return result['@context']
                return result
            return result
        except Exception as e:
            raise jsonld.JsonLdError(
                'Failed to load remote context',
                jsonld.JsonLdError.LOADING_CONTEXT_FAILED,
                {'url': url, 'cause': e}
            )

    def _resolve_context_urls(self, context, base):
        """
        Resolve all relative `@context` URLs in the given context by inline
        replacing them with absolute URLs.

        :param context: the context.
        :param base: the base IRI to use to resolve relative IRIs.
        """
        if not isinstance(context, dict):
            return context
        
        result = dict(context)
        
        if '@context' in result:
            ctx = result['@context']
            
            if isinstance(ctx, str):
                # Resolve relative URL to absolute
                result['@context'] = iri_resolver.resolve(ctx, base)
            elif isinstance(ctx, dict):
                # Recursively resolve nested context
                result['@context'] = self._resolve_context_urls(ctx, base)
            elif isinstance(ctx, list):
                # Resolve each URL in the list
                resolved_list = []
                for c in ctx:
                    if isinstance(c, str):
                        resolved_list.append(iri_resolver.resolve(c, base))
                    elif isinstance(c, dict):
                        resolved_list.append(self._resolve_context_urls(c, base))
                    else:
                        resolved_list.append(c)
                result['@context'] = resolved_list
        
        return result
