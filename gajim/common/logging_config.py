import gajim.common.logging_helpers
LOGGING = {
    'version': 1,
    'disable_existing_loggers': True,
    'formatters': {
        'standard' : {
            'format' : '%(asctime)s %(levelname)-2s %(name)-32s %(message)s'
        },
        'error': {
            'format' : '%(asctime)s %(levelname)-2s %(name)-32s %(message)s'
        },
        'fancyformatter' : {
            'fmt' : '%(asctime)s %(levelname)-2s %(name)-32s %(message)s',
            'datefmt' : '%x %H:%M:%S',
            'use_color' : True,
            '()': gajim.common.logging_helpers.FancyFormatter
        }
    },
    
    'handlers' : {
        'console' : {
            'class' : 'logging.StreamHandler',
            'level': 'DEBUG',
            'formatter': 'fancyformatter'
        },
        'info_file_handler' : {
            'class' : 'logging.handlers.RotatingFileHandler',
            'level' : 'INFO',
            'formatter' : 'standard',
            'filename' : gajim.common.configpaths.get('LOG_DIR')+'/info.log',
            'maxBytes' : 10485760, # 10MB
            'backupCount' : 20,
            'encoding' : 'utf8'
        },
        'error_file_handler' : {
            'class' : 'logging.handlers.RotatingFileHandler',
            'level' : 'ERROR',
            'formatter' : 'error',
            'filename' : gajim.common.configpaths.get('LOG_DIR')+'/errors.log',
            'maxBytes' : 10485760, # 10MB
            'backupCount' : 20,
            'encoding' : 'utf8'
        },
        'debug_file_handler' : {
            'class' : 'logging.handlers.RotatingFileHandler',
            'level' : 'DEBUG',
            'formatter' : 'standard',
            'filename' : gajim.common.configpaths.get('LOG_DIR')+'/debug.log',
            'maxBytes' : 10485760, # 10MB
            'backupCount' : 20,
            'encoding' : 'utf8'
        },
        'critical_file_handler' : {
            'class' : 'logging.handlers.RotatingFileHandler',
            'level' : 'CRITICAL',
            'formatter' : 'standard',
            'filename' : gajim.common.configpaths.get('LOG_DIR')+'/critical.log',
            'maxBytes' : 10485760, # 10MB
            'backupCount' : 20,
            'encoding' : 'utf8'
        },
        'warn_file_handler' : {
            'class' : 'logging.handlers.RotatingFileHandler',
            'level' : 'WARN',
            'formatter' : 'standard',
            'filename' : gajim.common.configpaths.get('LOG_DIR')+'/warn.log',
            'maxBytes' : 10485760, # 10MB
            'backupCount' : 20,
            'encoding' : 'utf8'
        }
    },
    'loggers' : {
        'gajim' : {
            'level' : 'WARNING',
            'propagate' : False,
            'handlers' : [
                'console',
                'info_file_handler',
                'error_file_handler',
                'critical_file_handler',
                'debug_file_handler',
                'warn_file_handler'
            ]
        },
        'nbxmpp' : {
            'level' : 'WARNING',
            'propagate' : False,
            'handlers' : [
                'console',
                'info_file_handler',
                'error_file_handler',
                'critical_file_handler',
                'debug_file_handler',
                'warn_file_handler'
            ]
        }
    }
}
    
 
