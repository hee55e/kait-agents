import {
  Blocks,
  Cable,
  Gauge,
  Key,
  Lock,
  Mic,
  MonitorCog,
  Palette,
  PlugZap,
  Settings,
  Sparkles,
  User,
  type LucideIcon,
} from 'lucide-react'

import type { TranslationKey } from '../../locales'

export type UserSettingsTabId = 'profile' | 'providers' | 'auxiliary' | 'connectors' | 'env' | 'vault' | 'executor' | 'voice' | 'segments' | 'appearance' | 'display' | 'performance'
export type AppearanceSectionId = 'language' | 'theme' | 'materials' | 'editor' | 'typography' | 'background'

export interface UserSettingsTabItem {
  id: UserSettingsTabId
  titleKey: TranslationKey
  compactKey: TranslationKey
  icon: LucideIcon
}

export interface AppearanceSectionItem {
  id: AppearanceSectionId
  titleKey: TranslationKey
  subtitleKey: TranslationKey
}

export interface UserSettingsNavigationGroup {
  titleKey: TranslationKey
  items: UserSettingsTabId[]
}

export interface MobileSettingsSectionDef {
  titleKey: TranslationKey
  items: UserSettingsTabId[]
}

export const USER_SETTINGS_TAB_ITEMS: UserSettingsTabItem[] = [
  {
    id: 'profile',
    titleKey: 'userSettings.tabs.profile',
    compactKey: 'userSettings.tabsCompact.profile',
    icon: User,
  },
  {
    id: 'providers',
    titleKey: 'userSettings.tabs.providers',
    compactKey: 'userSettings.tabsCompact.providers',
    icon: PlugZap,
  },
  {
    id: 'auxiliary',
    titleKey: 'userSettings.tabs.auxiliary',
    compactKey: 'userSettings.tabsCompact.auxiliary',
    icon: Sparkles,
  },
  {
    id: 'connectors',
    titleKey: 'userSettings.tabs.connectors',
    compactKey: 'userSettings.tabsCompact.connectors',
    icon: Cable,
  },
  {
    id: 'env',
    titleKey: 'userSettings.tabs.env',
    compactKey: 'userSettings.tabsCompact.env',
    icon: Key,
  },
  {
    id: 'vault',
    titleKey: 'userSettings.tabs.vault',
    compactKey: 'userSettings.tabsCompact.vault',
    icon: Lock,
  },
  {
    id: 'executor',
    titleKey: 'userSettings.tabs.executor',
    compactKey: 'userSettings.tabsCompact.executor',
    icon: Settings,
  },
  {
    id: 'voice',
    titleKey: 'userSettings.tabs.voice',
    compactKey: 'userSettings.tabsCompact.voice',
    icon: Mic,
  },
  {
    id: 'segments',
    titleKey: 'userSettings.tabs.segments',
    compactKey: 'userSettings.tabsCompact.segments',
    icon: Blocks,
  },
  {
    id: 'appearance',
    titleKey: 'userSettings.tabs.appearance',
    compactKey: 'userSettings.tabsCompact.appearance',
    icon: Palette,
  },
  {
    id: 'display',
    titleKey: 'userSettings.tabs.display',
    compactKey: 'userSettings.tabsCompact.display',
    icon: MonitorCog,
  },
  {
    id: 'performance',
    titleKey: 'userSettings.tabs.performance',
    compactKey: 'userSettings.tabsCompact.performance',
    icon: Gauge,
  },
]

export const USER_SETTINGS_DESKTOP_NAV_GROUPS: UserSettingsNavigationGroup[] = [
  {
    titleKey: 'userSettings.mobile.sections.account',
    items: ['profile', 'appearance', 'voice'],
  },
  {
    titleKey: 'userSettings.mobile.sections.workspace',
    items: ['providers', 'auxiliary', 'connectors', 'env', 'vault', 'executor', 'segments'],
  },
  {
    titleKey: 'userSettings.mobile.sections.advanced',
    items: ['display', 'performance'],
  },
]

export const APPEARANCE_SECTION_ITEMS: AppearanceSectionItem[] = [
  {
    id: 'language',
    titleKey: 'userSettings.appearance.language.title',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.language',
  },
  {
    id: 'theme',
    titleKey: 'userSettings.appearance.themeMode',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.theme',
  },
  {
    id: 'materials',
    titleKey: 'userSettings.appearance.sectionNav.materialsTitle',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.materials',
  },
  {
    id: 'editor',
    titleKey: 'userSettings.appearance.diffEditor.title',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.editor',
  },
  {
    id: 'typography',
    titleKey: 'userSettings.appearance.font.title',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.typography',
  },
  {
    id: 'background',
    titleKey: 'settings.customBackground.title',
    subtitleKey: 'userSettings.appearance.sectionNav.sections.background',
  },
]

export const MOBILE_SETTINGS_SECTION_DEFINITIONS: MobileSettingsSectionDef[] = [
  {
    titleKey: 'userSettings.mobile.sections.account',
    items: ['profile', 'appearance', 'voice'],
  },
  {
    titleKey: 'userSettings.mobile.sections.workspace',
    items: ['providers', 'auxiliary', 'connectors', 'env', 'vault', 'executor', 'segments'],
  },
  {
    titleKey: 'userSettings.mobile.sections.advanced',
    items: ['display', 'performance'],
  },
]

export const MOBILE_SETTINGS_CARD_TITLE_KEYS: Record<UserSettingsTabId, TranslationKey> = {
  profile: 'userSettings.mobile.cards.profileTitle',
  providers: 'userSettings.mobile.cards.providersTitle',
  auxiliary: 'userSettings.mobile.cards.auxiliaryTitle',
  connectors: 'userSettings.mobile.cards.connectorsTitle',
  env: 'userSettings.mobile.cards.envTitle',
  vault: 'userSettings.mobile.cards.vaultTitle',
  executor: 'userSettings.mobile.cards.executorTitle',
  voice: 'userSettings.mobile.cards.voiceTitle',
  segments: 'userSettings.mobile.cards.segmentsTitle',
  appearance: 'userSettings.mobile.cards.appearanceTitle',
  display: 'userSettings.mobile.cards.displayTitle',
  performance: 'userSettings.mobile.cards.performanceTitle',
}

export const MOBILE_SETTINGS_CARD_SUBTITLE_KEYS: Record<UserSettingsTabId, TranslationKey> = {
  profile: 'userSettings.mobile.cards.profileSubtitle',
  providers: 'userSettings.mobile.cards.providersSubtitle',
  auxiliary: 'userSettings.mobile.cards.auxiliarySubtitle',
  connectors: 'userSettings.mobile.cards.connectorsSubtitle',
  env: 'userSettings.mobile.cards.envSubtitle',
  vault: 'userSettings.mobile.cards.vaultSubtitle',
  executor: 'userSettings.mobile.cards.executorSubtitle',
  voice: 'userSettings.mobile.cards.voiceSubtitle',
  segments: 'userSettings.mobile.cards.segmentsSubtitle',
  appearance: 'userSettings.mobile.cards.appearanceSubtitle',
  display: 'userSettings.mobile.cards.displaySubtitle',
  performance: 'userSettings.mobile.cards.performanceSubtitle',
}
