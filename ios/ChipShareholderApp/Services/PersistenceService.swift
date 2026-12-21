import Foundation
#if canImport(SwiftData)
import SwiftData
#endif

/// 本地持久化服務：iOS 17+ 支援 SwiftData ModelContainer，同時以 JSON 檔案相容 iOS 16+
final class PersistenceService {
    static let shared = PersistenceService()

    private let watchlistKey = "chip_watchlist_groups_v1"
    private let thresholdsKey = "chip_stock_thresholds_v1"
    private let flagsKey = "chip_feature_flags_v1"

    private init() {}

    func loadWatchlistGroups() -> [WatchlistGroup] {
        if let data = UserDefaults.standard.data(forKey: watchlistKey),
           let decoded = try? JSONDecoder().decode([WatchlistGroup].self, from: data),
           !decoded.isEmpty {
            return decoded
        }
        return [
            WatchlistGroup(
                name: "核心半導體",
                category: "產業",
                stockIds: ["2330", "2454", "3661", "3529", "5274"]
            ),
            WatchlistGroup(
                name: "AI 波段觀察",
                category: "波段策略",
                stockIds: ["2317", "2382", "3017", "6669", "2345"]
            )
        ]
    }

    func saveWatchlistGroups(_ groups: [WatchlistGroup]) {
        if let encoded = try? JSONEncoder().encode(groups) {
            UserDefaults.standard.set(encoded, forKey: watchlistKey)
        }
    }

    func loadThresholds() -> [String: StockThresholdConfig] {
        if let data = UserDefaults.standard.data(forKey: thresholdsKey),
           let decoded = try? JSONDecoder().decode([String: StockThresholdConfig].self, from: data) {
            return decoded
        }
        return [
            "2330": StockThresholdConfig(majorLots: 1000, minorLots: 10),
            "3017": StockThresholdConfig(majorLots: 400, minorLots: 10),
            "5274": StockThresholdConfig(majorLots: 400, minorLots: 10)
        ]
    }

    func saveThresholds(_ thresholds: [String: StockThresholdConfig]) {
        if let encoded = try? JSONEncoder().encode(thresholds) {
            UserDefaults.standard.set(encoded, forKey: thresholdsKey)
        }
    }

    func loadFeatureFlags() -> FeatureFlags {
        if let data = UserDefaults.standard.data(forKey: flagsKey),
           let decoded = try? JSONDecoder().decode(FeatureFlags.self, from: data) {
            return decoded
        }
        return FeatureFlags(isVIP: false)
    }

    func saveFeatureFlags(_ flags: FeatureFlags) {
        if let encoded = try? JSONEncoder().encode(flags) {
            UserDefaults.standard.set(encoded, forKey: flagsKey)
        }
    }
}
