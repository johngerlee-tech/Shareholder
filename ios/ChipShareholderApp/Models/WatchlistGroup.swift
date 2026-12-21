import Foundation
#if canImport(SwiftData)
import SwiftData
#endif

/// 自選股群組（跨 iOS 16/17 使用的 Codable 值型別，並可映射至 SwiftData）
struct WatchlistGroup: Codable, Identifiable, Hashable {
    var id: UUID = UUID()
    var name: String
    var category: String // 主題 / 產業 / 波段策略 / 持股狀態
    var stockIds: [String]
}

/// 個股專屬大／小股東門檻設定（依股本大小彈性調整）
struct StockThresholdConfig: Codable, Hashable {
    var majorLots: Int = 1000
    var minorLots: Int = 10
}

#if canImport(SwiftData)
@available(iOS 17.0, *)
@Model
final class PersistedWatchlistGroup {
    @Attribute(.unique) var groupId: UUID
    var name: String
    var category: String
    var stockIdsCSV: String
    var updatedAt: Date

    init(groupId: UUID = UUID(), name: String, category: String, stockIds: [String]) {
        self.groupId = groupId
        self.name = name
        self.category = category
        self.stockIdsCSV = stockIds.joined(separator: ",")
        self.updatedAt = Date()
    }

    var asStruct: WatchlistGroup {
        let ids = stockIdsCSV.split(separator: ",").map(String.init).filter { !$0.isEmpty }
        return WatchlistGroup(id: groupId, name: name, category: category, stockIds: ids)
    }
}
#endif
