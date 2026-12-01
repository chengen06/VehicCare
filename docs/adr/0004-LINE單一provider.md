# 本公司 3 家店的 LINE 官方帳號放在同一個 provider

每家店有自己的 LINE 官方帳號與 Messaging API channel。LINE 的 userId 依 provider 發放：同一個 provider 底下，同一位使用者的 userId 相同；不同 provider 就不同，而且 channel 建好後不能搬到別的 provider。我們把 3 家店的官方帳號建在本公司同一個 provider 底下，車主在本公司各店之間改綁時不用重新綁定。

## Consequences

- 第二期其他維修中心的官方帳號要不要放進同一個 provider，第二期再決定。放在一起會讓跨店認出同一位車主，和資料隔離的承諾有衝突，所以傾向分開放。
