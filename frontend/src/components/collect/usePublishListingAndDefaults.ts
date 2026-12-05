import { useCallback, useEffect, useRef, useState } from 'react'
import { publishApi } from '../../api'
import type {
  PublishListingField,
  PublishListingOptions,
  PublishListingSelection,
  PublishSkuMapping,
} from '../../api'
import type { Store } from '../../types'
import type { PayloadConfigBundle } from './useCategoryFallbackReview'

export interface UsePublishListingAndDefaultsParams {
  recordId: string
  recordVersion: string
  pickedStoreIds: string[]
  selectedStores: Store[]
  listingContext: string
  listingTarget: (store: Store) => { target_platform: string; endpoint_mode: string }
  buildPayloadForStore: (storeId?: string) => PayloadConfigBundle
  mountedRef: React.RefObject<boolean>
  latestRecordVersionRef: React.RefObject<string>
  setPublishError: (err: string | null) => void
}

export function usePublishListingAndDefaults({
  recordId,
  recordVersion,
  pickedStoreIds,
  selectedStores,
  listingContext,
  listingTarget,
  buildPayloadForStore,
  mountedRef,
  latestRecordVersionRef,
  setPublishError,
}: UsePublishListingAndDefaultsParams) {
  const [listingBusyKey, setListingBusyKey] = useState<string | null>(null)
  const [optionsByStore, setOptionsByStore] = useState<Record<string, PublishListingOptions>>({})
  const [optionsContext, setOptionsContext] = useState('')
  const [categoryParent, setCategoryParent] = useState<string | undefined>()
  const [listingByStore, setListingByStore] = useState<Record<string, PublishListingSelection>>({})
  const [skuMappingByStore, setSkuMappingByStore] = useState<Record<string, PublishSkuMapping>>({})
  const [catPropValues, setCatPropValues] = useState<
    Record<string, Record<string, string | string[]>>
  >({})
  const [catPropContext, setCatPropContext] = useState('')
  const [catPropSaved, setCatPropSaved] = useState<string | null>(null)
  const [savedDefaults, setSavedDefaults] = useState<{
    context: string
    props: Record<string, Record<string, string | string[]>>
  } | null>(null)
  const [defaultsBusy, setDefaultsBusy] = useState(false)

  const listingSeqRef = useRef(0)
  const defaultsSeqRef = useRef(0)
  const listingTargetKey = `${listingContext}::${selectedStores.map(s => s.id).join(',')}`
  const latestListingTargetKeyRef = useRef(listingTargetKey)
  const editedRecordRef = useRef(recordVersion)

  useEffect(() => {
    latestListingTargetKeyRef.current = listingTargetKey
    listingSeqRef.current += 1
    setListingBusyKey(null)
  }, [listingTargetKey])

  useEffect(() => {
    if (editedRecordRef.current === recordVersion) return
    editedRecordRef.current = recordVersion
    defaultsSeqRef.current += 1
    setDefaultsBusy(false)
    setCatPropValues({})
    setCatPropContext('')
    setCatPropSaved(null)
  }, [recordVersion])

  const activeCatProps = catPropContext === listingContext
  const listingBusy = listingBusyKey === listingTargetKey

  const loadListingOptions = useCallback(
    async (parent = categoryParent) => {
      const seq = ++listingSeqRef.current
      const expectedTargetKey = listingTargetKey
      const expectedContext = listingContext
      const expectedRecordVersion = recordVersion
      const targetStores = selectedStores
      setListingBusyKey(expectedTargetKey)
      setPublishError(null)
      try {
        const entries: Array<readonly [string, PublishListingOptions]> = []
        for (const store of targetStores) {
          const options = await publishApi.listingOptions({
            collected_item_id: recordId,
            store_id: store.id,
            ...listingTarget(store),
            category_parent_id: parent,
            ...buildPayloadForStore(store.id),
          })
          if (
            !mountedRef.current ||
            listingSeqRef.current !== seq ||
            latestRecordVersionRef.current !== expectedRecordVersion ||
            latestListingTargetKeyRef.current !== expectedTargetKey
          ) {
            return
          }
          entries.push([store.id, options] as const)
        }
        setOptionsContext(expectedContext)
        setOptionsByStore(Object.fromEntries(entries))
        setListingByStore(
          Object.fromEntries(
            entries.map(([id, options]) => {
              const choices: PublishListingSelection = Object.fromEntries(
                Object.entries(options.listing).flatMap(([key, control]) =>
                  key === 'shelf_status' || key === 'shelf_time' || control.current == null
                    ? []
                    : [[key, control.current]],
                ),
              )
              if (options.listing.shelf_status?.options.some(row => row.value === 'instock')) {
                choices.shelf_status = 'instock'
              }
              return [id, choices]
            }),
          ),
        )
        setSkuMappingByStore({})
      } catch (err) {
        if (
          !mountedRef.current ||
          listingSeqRef.current !== seq ||
          latestListingTargetKeyRef.current !== expectedTargetKey
        ) {
          return
        }
        setPublishError(err instanceof Error ? err.message : String(err))
      } finally {
        if (mountedRef.current && listingSeqRef.current === seq) {
          setListingBusyKey(current => (current === expectedTargetKey ? null : current))
        }
      }
    },
    [
      buildPayloadForStore,
      categoryParent,
      latestRecordVersionRef,
      listingContext,
      listingTarget,
      listingTargetKey,
      mountedRef,
      recordId,
      recordVersion,
      selectedStores,
      setPublishError,
    ],
  )

  const catPropsFor = useCallback(
    (storeId: string): Record<string, string | string[]> | null => {
      if (!activeCatProps) return null
      const filled: Record<string, string | string[]> = {}
      for (const [name, raw] of Object.entries(catPropValues[storeId] || {})) {
        const value = Array.isArray(raw)
          ? raw.map(text => text.trim()).filter(Boolean)
          : raw.trim()
        if (value.length) filled[name] = value
      }
      return Object.keys(filled).length ? filled : null
    },
    [activeCatProps, catPropValues],
  )

  const setCatChoice = useCallback((storeId: string, name: string, value: string | string[]) => {
    setCatPropValues(previous => ({
      ...previous,
      [storeId]: { ...previous[storeId], [name]: value },
    }))
    setCatPropSaved(null)
  }, [])

  const loadCatPropDefaults = useCallback(async () => {
    const seq = ++defaultsSeqRef.current
    const expectedRecordVersion = recordVersion
    const expectedListingContext = listingContext
    setDefaultsBusy(true)
    setPublishError(null)
    try {
      const entries = await Promise.all(
        pickedStoreIds.map(async id => {
          const categoryId = optionsByStore[id]?.category_id
          if (!categoryId) return [id, {}] as const
          const result = await publishApi.getCategoryProps(id, categoryId)
          return [id, result.props] as const
        }),
      )
      if (
        !mountedRef.current ||
        defaultsSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setSavedDefaults({ context: expectedListingContext, props: Object.fromEntries(entries) })
    } catch (err) {
      if (
        !mountedRef.current ||
        defaultsSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && defaultsSeqRef.current === seq) {
        setDefaultsBusy(false)
      }
    }
  }, [
    latestRecordVersionRef,
    listingContext,
    mountedRef,
    optionsByStore,
    pickedStoreIds,
    recordVersion,
    setPublishError,
  ])

  const removeCatPropDefault = useCallback(
    async (storeId: string, name: string) => {
      const categoryId = optionsByStore[storeId]?.category_id
      if (!categoryId || optionsContext !== listingContext) return
      const seq = ++defaultsSeqRef.current
      const expectedRecordVersion = recordVersion
      const expectedListingContext = listingContext
      setDefaultsBusy(true)
      setPublishError(null)
      try {
        const result = await publishApi.saveCategoryProps(
          storeId,
          categoryId,
          { [name]: null },
          { merge: true },
        )
        if (
          !mountedRef.current ||
          defaultsSeqRef.current !== seq ||
          latestRecordVersionRef.current !== expectedRecordVersion
        ) {
          return
        }
        setSavedDefaults(previous =>
          previous?.context === expectedListingContext
            ? { ...previous, props: { ...previous.props, [storeId]: result.props } }
            : previous,
        )
      } catch (err) {
        if (
          !mountedRef.current ||
          defaultsSeqRef.current !== seq ||
          latestRecordVersionRef.current !== expectedRecordVersion
        ) {
          return
        }
        setPublishError(err instanceof Error ? err.message : String(err))
      } finally {
        if (mountedRef.current && defaultsSeqRef.current === seq) {
          setDefaultsBusy(false)
        }
      }
    },
    [
      latestRecordVersionRef,
      listingContext,
      mountedRef,
      optionsByStore,
      optionsContext,
      recordVersion,
      setPublishError,
    ],
  )

  const saveCatPropDefaults = useCallback(async () => {
    const seq = ++defaultsSeqRef.current
    const expectedRecordVersion = recordVersion
    const expectedListingContext = listingContext
    try {
      let saved = 0
      for (const storeId of pickedStoreIds) {
        const props = catPropsFor(storeId)
        if (!props) continue
        const categoryId = optionsByStore[storeId]?.category_id
        if (optionsContext !== listingContext || !categoryId) {
          throw new Error('请重新读取目标店铺的发布类目')
        }
        const result = await publishApi.saveCategoryProps(storeId, categoryId, props, {
          merge: true,
        })
        if (
          !mountedRef.current ||
          defaultsSeqRef.current !== seq ||
          latestRecordVersionRef.current !== expectedRecordVersion
        ) {
          return
        }
        setSavedDefaults(previous =>
          previous?.context === expectedListingContext
            ? { ...previous, props: { ...previous.props, [storeId]: result.props } }
            : previous,
        )
        saved += 1
      }
      setCatPropSaved(
        saved > 0
          ? `已保存 ${saved} 家店的类目默认属性，同类目商品以后自动套用`
          : '还没有填写任何属性值',
      )
    } catch (err) {
      if (
        !mountedRef.current ||
        defaultsSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    }
  }, [
    catPropsFor,
    latestRecordVersionRef,
    listingContext,
    mountedRef,
    optionsByStore,
    optionsContext,
    pickedStoreIds,
    recordVersion,
    setPublishError,
  ])

  const updateListingChoice = useCallback(
    (storeId: string, field: PublishListingField, value: string | string[]) => {
      setListingByStore(previous => {
        const choices = { ...previous[storeId] }
        if (value === '') delete choices[field]
        else {
          choices[field] = value
          if (field === 'shelf_status') delete choices.shelf_time
          if (field === 'shelf_time') delete choices.shelf_status
        }
        return { ...previous, [storeId]: choices }
      })
    },
    [],
  )

  const updateSkuMapping = useCallback(
    (storeId: string, pid: string, key: string, value: string) => {
      setSkuMappingByStore(previous => {
        const mapping = { ...previous[storeId] }
        const props = key === 'pid' ? {} : { ...mapping[pid] }
        if (value) props[key] = value
        else delete props[key]
        mapping[pid] = props
        return { ...previous, [storeId]: mapping }
      })
    },
    [],
  )

  const syncAfterPublish = useCallback(
    (expectedListingContext: string) => {
      if (!activeCatProps) setCatPropValues({})
      setCatPropContext(expectedListingContext)
      setCatPropSaved(null)
    },
    [activeCatProps],
  )

  return {
    listingBusy,
    optionsByStore,
    optionsContext,
    categoryParent,
    setCategoryParent,
    listingByStore,
    skuMappingByStore,
    catPropValues,
    catPropSaved,
    savedDefaults,
    defaultsBusy,
    activeCatProps,
    loadListingOptions,
    catPropsFor,
    setCatChoice,
    loadCatPropDefaults,
    removeCatPropDefault,
    saveCatPropDefaults,
    updateListingChoice,
    updateSkuMapping,
    syncAfterPublish,
  }
}
