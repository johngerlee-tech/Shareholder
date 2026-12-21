import SwiftUI

struct MainTabView: View {
    @EnvironmentObject private var appState: AppState

    var body: some View {
        VStack(spacing: 0) {
            TabView(selection: $appState.selectedTab) {
                WatchlistView()
                    .tabItem {
                        Label(MainTab.watchlist.title, systemImage: MainTab.watchlist.systemImage)
                    }
                    .tag(MainTab.watchlist)

                RankingView()
                    .tabItem {
                        Label(MainTab.ranking.title, systemImage: MainTab.ranking.systemImage)
                    }
                    .tag(MainTab.ranking)

                StrategyView()
                    .tabItem {
                        Label(MainTab.strategy.title, systemImage: MainTab.strategy.systemImage)
                    }
                    .tag(MainTab.strategy)

                StockDetailView()
                    .tabItem {
                        Label(MainTab.stockDetail.title, systemImage: MainTab.stockDetail.systemImage)
                    }
                    .tag(MainTab.stockDetail)

                SettingsView()
                    .tabItem {
                        Label(MainTab.settings.title, systemImage: MainTab.settings.systemImage)
                    }
                    .tag(MainTab.settings)
            }
            .tint(StockTheme.accentGold)

            // Freemium 免費版資訊橫幅（VIP 透過 FeatureFlags 自動隱藏）
            if !appState.featureFlags.isAdFree {
                HStack(spacing: 8) {
                    Image(systemName: "crown.fill")
                        .foregroundColor(StockTheme.accentGold)
                        .font(.caption)
                    Text("免費版：支援近 26 週集保回溯與 2 組自選群組")
                        .font(.caption2)
                        .foregroundColor(.secondary)
                    Spacer()
                    Button("體驗 VIP") {
                        appState.selectedTab = .settings
                    }
                    .font(.caption2.bold())
                    .foregroundColor(StockTheme.accentGold)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .background(Color(UIColor.tertiarySystemBackground))
            }
        }
    }
}
