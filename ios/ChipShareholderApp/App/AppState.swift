import Foundation
import SwiftUI

enum MainTab: Int, CaseIterable, Identifiable {
    case watchlist = 0
    case ranking = 1
    case strategy = 2
    case stockDetail = 3
    case settings = 4

    var id: Int { rawValue }
    var title: String {
        switch self {
        case .watchlist: return "自選股"
        case .ranking: return "籌碼排行"
        case .strategy: return "策略選股"
        case .stockDetail: return "個股詳情"
        case .settings: return "設定通知"
        }
    }

    var systemImage: String {
        switch self {
        case .watchlist: return "star.fill"
        case .ranking: return "chart.bar.xaxis"
        case .strategy: return "line.3.horizontal.decrease.circle.fill"
        case .stockDetail: return "waveform.path.ecg"
        case .settings: return "bell.badge.fill"
        }
    }
}

enum StockDetailSection: String, CaseIterable, Identifiable {
    case technical = "技術走勢"
    case chips = "籌碼動向"
    case fundamental = "基本面"
    case news = "相關新聞"

    var id: String { rawValue }
}

@MainActor
final class AppState: ObservableObject {
    @Published var selectedTab: MainTab = .ranking
    @Published var activeStockId: String = "2330"
    @Published var activeDetailSection: StockDetailSection = .chips

    @Published var watchlistGroups: [WatchlistGroup] = []
    @Published var stockThresholds: [String: StockThresholdConfig] = [:]
    @Published var featureFlags: FeatureFlags = FeatureFlags(isVIP: false)

    @Published var useOfflineMock: Bool = false
    @Published var apiBaseURL: String = "https://chip-shareholder-api.onrender.com/api/v1"
    @Published var preferredColorScheme: ColorScheme? = .dark

    // 推播開關
    @Published var weeklyTDCCPushEnabled: Bool = true
    @Published var dailyInstPushEnabled: Bool = true
    @Published var priceAlertPushEnabled: Bool = true

    private let persistence = PersistenceService.shared

    init() {
        self.watchlistGroups = persistence.loadWatchlistGroups()
        self.stockThresholds = persistence.loadThresholds()
        self.featureFlags = persistence.loadFeatureFlags()
    }

    func openStock(_ stockId: String, section: StockDetailSection = .chips) {
        activeStockId = stockId
        activeDetailSection = section
        selectedTab = .stockDetail
    }

    func threshold(for stockId: String) -> StockThresholdConfig {
        stockThresholds[stockId] ?? StockThresholdConfig(majorLots: 1000, minorLots: 10)
    }

    func setThreshold(for stockId: String, majorLots: Int, minorLots: Int = 10) {
        stockThresholds[stockId] = StockThresholdConfig(majorLots: majorLots, minorLots: minorLots)
        persistence.saveThresholds(stockThresholds)
    }

    func isWatched(_ stockId: String) -> Bool {
        watchlistGroups.contains { $0.stockIds.contains(stockId) }
    }

    func toggleWatch(_ stockId: String, groupIndex: Int = 0) {
        guard !watchlistGroups.isEmpty else { return }
        if isWatched(stockId) {
            for idx in watchlistGroups.indices {
                watchlistGroups[idx].stockIds.removeAll { $0 == stockId }
            }
        } else {
            let safeIdx = min(max(0, groupIndex), watchlistGroups.count - 1)
            if !watchlistGroups[safeIdx].stockIds.contains(stockId) {
                watchlistGroups[safeIdx].stockIds.append(stockId)
            }
        }
        persistence.saveWatchlistGroups(watchlistGroups)
    }

    func addStock(_ stockId: String, toGroup groupId: UUID) {
        if let idx = watchlistGroups.firstIndex(where: { $0.id == groupId }) {
            if !watchlistGroups[idx].stockIds.contains(stockId) {
                watchlistGroups[idx].stockIds.append(stockId)
                persistence.saveWatchlistGroups(watchlistGroups)
            }
        }
    }

    func addWatchlistGroup(name: String, category: String) -> Bool {
        guard watchlistGroups.count < featureFlags.maxWatchlistGroups else {
            return false
        }
        watchlistGroups.append(WatchlistGroup(name: name, category: category, stockIds: []))
        persistence.saveWatchlistGroups(watchlistGroups)
        return true
    }

    func setVIP(_ enabled: Bool) {
        featureFlags.isVIP = enabled
        persistence.saveFeatureFlags(featureFlags)
    }
}
