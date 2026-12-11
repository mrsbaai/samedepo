<?php

declare(strict_types=1);

namespace App\Models;

use App\Models\Concerns\BelongsToOwner;
use Illuminate\Database\Eloquent\Factories\HasFactory;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\BelongsTo;
use Illuminate\Database\Eloquent\Relations\HasMany;

class Withdrawal extends Model
{
    public const ERROR_LABELS = [
        'treasury_insufficient_funds' => 'Waiting for treasury funds',
        'fee_unavailable' => 'Waiting for a network fee estimate',
        'fee_conversion_failed' => 'Waiting for a USD valuation',
        'gas_unavailable' => 'Waiting for treasury gas',
        'insufficient_gas' => 'Waiting for treasury gas',
        'energy_rental_pending' => 'Renting network energy…',
        'broadcast_failed' => 'Last send attempt failed; retrying',
        'energy_float_low' => 'Waiting for TronSave float top-up',
        'energy_rent_unavailable' => 'Energy rental unavailable; retrying',
        'funds_locked' => 'Waiting for recent XMR deposits to unlock',
        'wallet_syncing' => 'Wallet is syncing; retrying',
    ];

    use BelongsToOwner;
    use HasFactory;

    protected $fillable = [
        'user_id',
        'network',
        'gross_amount',
        'network_fee',
        'network_fee_native',
        'consolidation_fee',
        'amount_sent',
        'usd_value',
        'destination_address',
        'mode',
        'status',
        'last_error',
        'attempts',
        'tx_hash',
        'decided_at',
        'decided_by',
        'sent_at',
        'replaced_tx_hashes',
        'last_broadcast_at',
    ];

    protected function casts(): array
    {
        return [
            'gross_amount' => 'decimal:8',
            'network_fee' => 'decimal:8',
            'network_fee_native' => 'decimal:8',
            'consolidation_fee' => 'decimal:8',
            'amount_sent' => 'decimal:8',
            'usd_value' => 'decimal:2',
            'decided_at' => 'datetime',
            'sent_at' => 'datetime',
            'attempts' => 'integer',
            'reconcile_attempts' => 'integer',
            'replaced_tx_hashes' => 'array',
            'last_broadcast_at' => 'datetime',
        ];
    }

    public function isSending(): bool
    {
        return $this->status === 'approved' || ($this->mode === 'instant' && $this->status === 'pending');
    }

    public function needsApproval(): bool
    {
        return $this->status === 'pending' && $this->mode !== 'instant';
    }

    public function lastErrorLabel(): ?string
    {
        if ($this->last_error === null) {
            return null;
        }

        $code = explode(':', $this->last_error, 2)[0];

        return self::ERROR_LABELS[$code] ?? 'Needs operator attention';
    }

    public function user(): BelongsTo
    {
        return $this->belongsTo(User::class);
    }

    public function decidedBy(): BelongsTo
    {
        return $this->belongsTo(User::class, 'decided_by');
    }

    public function ledgerEntries(): HasMany
    {
        return $this->hasMany(LedgerEntry::class);
    }
}
