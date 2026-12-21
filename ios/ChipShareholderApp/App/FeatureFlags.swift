import Foundation

/// Freemium 商業模式 Feature Flag 權限控制
struct FeatureFlags: Codable, Equatable {
    var isVIP: Bool = false

    /// 免費版上限 2 組自選群組；VIP 無上限
    var maxWatchlistGroups: Int { isVIP ? 99 : 2 }

    /// 免費版僅看近 26 週歷史；VIP 解鎖完整歷史回溯
    var historyWeeksLimit: Int { isVIP ? 260 : 26 }

    /// 是否解鎖進階複合策略選股
    var canAccessVIPStrategies: Bool { isVIP }

    /// 是否隱藏免費版底部資訊橫幅廣告
    var isAdFree: Bool { isVIP }
}
