# Changelog

All notable changes to `astrbot_plugin_aihot` are documented in this file.

## [Unreleased]

- Removed the `qq_official`-only `support_platforms` restriction so the plugin is listed for all platforms, and added `category: utility` (`8b8ff65`).
- Added `links` (`homepage`, `issues`) and bilingual `.astrbot-plugin/i18n/` metadata (`zh-CN`, `en-US`).

## [1.2.1] - 2026-12-22

- Simplified card and text timestamps and unified user-facing copy (`9a7d5c6`).
- Polished README and plugin metadata (`e50373e`).

## [1.2.0] - 2026-12-22

- Improved AI HOT cards, commands, and request reuse, and added MiniMax quota reset monitoring (`ca61d48`).
- Streamlined queries and required explicit subscription cleanup (`5836e10`).
- Added support for custom minute, hour, and day query windows (`0d289fe`).

## [1.1.0] - 2026-12-15

- Added `/aihot link` lookup for original links from rendered cards and respected platform link visibility (`be1f2a3`).
- Rendered selections and search results as mobile-friendly dark cards with multi-page notification resume (`cac64fc`, `92af643`, `7ba9214`).
- Added multi-provider quota reset monitoring, selected radar, and periodic push digests (`0f22c24`).
- Aligned report schedules and hardened notification delivery across retries (`d6a2029`).

## [1.0.3] - 2026-08-08

- Maintenance release with README, configuration, and packaging refinements.
